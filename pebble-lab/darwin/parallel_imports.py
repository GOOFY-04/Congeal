"""Private import tables for ARM64 workers.

Entry tables and counters belong to one lane. Only committed shared rounds
can change the owner of a published uncontested pthread lock. A lane never
waits, queues a waiter or changes a tag. Only the scheduler may publish
a successful slice's counters. Gate registers are checked by the same
native predicates as the serial machine.
"""
import ctypes as ct

import unicorn as u
from unicorn.unicorn_py3.unicorn import uclib, uccallback
from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_X0 as X0

from native_gate import (Entry, Gate, DrawRun, MATH, LDEXP, SINCOS, THREAD_IDENTITY,
                         Ownership, TLV, TSD, VECTOR, PATTERN16, BULK_MEMORY, P, Q, U, SERVICE, NIL_ARC, WORKER_OBJC, PoolRun, PassRun,
                         MUTEX, RW_LOCK, UNFAIR, PlacementRun,
                         CLOCK_KINDS, WALL_TIME, TIME_SPEC, TLV_SLOTS, TLVTable)

# Distinct from the serial predicates. These operate on owner words with
# Windows interlocked instructions while the scheduler is parked.
WORKER_MUTEX, WORKER_RW, WORKER_UNFAIR = 16777216, 33554432, 1 << 31
WORKER_NOTIFY = WORKER_MUTEX | WORKER_RW
WORKER_DISPOSE = WORKER_OBJC | WORKER_RW


class ScalarImports:
    """Freeze a short allowlist once per canonical machine."""

    def __init__(self, parent):
        self.dll = parent.dll
        self.count = parent.state.count
        self.base = parent.state.gate
        self.code = bytes.fromhex('211000d4c0035fd6') * self.count
        table = (Entry*self.count)()
        self.entries = {}
        self.routes = (ct.c_uint8 * self.count)()
        self.allow_data = parent.inline_data
        self.vectors = set()
        self.patterns = set()
        self.pattern_calls = self.bulk_calls = 0
        self.bulk = set()
        self.clocks = set()
        self.clock_calls = self.wall_calls = 0
        self.locks = set()
        self.notify = set()
        self.notify_calls = self.queued_notifications = self.dispose_calls = 0
        self.dispose = set()
        self.unfair = set()
        self.lock_calls = self.rw_calls = self.unfair_calls = self.joined_readers = 0
        self.texture_queries = self.render_sends = self.empty_pools = self.pass_sends = 0
        self.nil_calls = self.pool_calls = self.heap_calls = self.resource_calls = self.texture_links = self.storage_queries = 0
        self.allow_pools = bool(parent.state.pools)
        self.descriptor_calls = self.descriptors = self.placement_calls = 0
        for index, entry in enumerate(parent.state.entries[:self.count]):
            if (entry.kind == NIL_ARC or (entry.kind == SERVICE and
                    (entry.reg == 1 or self.allow_pools and entry.reg in (2, 3)))):
                # No service pointer, object table or parent ARC state.
                # reg 0 is nil ARC, 1 is msgSend, 2/3 are pool push/pop.
                self.routes[index] = 3 if entry.kind == SERVICE and entry.reg == 1 and self.allow_data else 1
                table[index] = Entry(None, 0, WORKER_OBJC, 0 if entry.kind == NIL_ARC else entry.reg)
                self.entries[index] = parent.vm.imports[self.base+8*index][1:]
                continue
            if not entry.kind:
                name = parent.vm.imports[self.base+8*index][1:]
                if name in ('pthread_cond_signal', 'pthread_cond_broadcast') and name in parent.vm.extension.functions:
                    self.routes[index] = 1
                    table[index] = Entry(None, 0, WORKER_NOTIFY, int(name == 'pthread_cond_broadcast'))
                    self.entries[index] = name
                    self.notify.add(index)
                elif name == '_Block_object_dispose' and self.allow_data and name not in parent.vm.extension.functions:
                    from blocks_abi import Blocks
                    from runtime import Darwin
                    if (type(parent.vm.callbacks) is Blocks and parent.vm.frameworks
                            and parent.vm.service == Darwin.service.__get__(parent.vm)):
                        self.routes[index] = 2
                        table[index] = Entry(None, 0, WORKER_DISPOSE, 0)
                        self.entries[index] = name
                        self.dispose.add(index)
                continue
            if entry.kind == UNFAIR and self.allow_data and hasattr(uclib, 'congeal_import_lock_v1'):
                self.routes[index] = 2
                table[index] = Entry(None, 0, WORKER_UNFAIR, entry.reg)
                self.entries[index] = parent.vm.imports[self.base+8*index][1:]
                self.unfair.add(index)
                continue
            if entry.kind in (MUTEX, RW_LOCK):
                self.routes[index] = 1
                worker = WORKER_MUTEX if entry.kind == MUTEX else WORKER_RW
                table[index] = Entry(None, 0, worker, entry.reg)
                self.entries[index] = parent.vm.imports[self.base+8*index][1:]
                self.locks.add(index)
                continue
            if entry.kind == BULK_MEMORY and self.allow_data:
                self.bulk.add(index)
            if entry.kind == PATTERN16 and self.allow_data:
                self.patterns.add(index)
            if entry.kind == VECTOR and self.allow_data:
                self.vectors.add(index)
            if entry.kind in CLOCK_KINDS:
                if entry.kind in (WALL_TIME, TIME_SPEC) and not parent.short_writes:
                    continue
                self.clocks.add(index)
            if (entry.kind == THREAD_IDENTITY or entry.kind in CLOCK_KINDS or
                    (entry.kind in (TSD, TLV, VECTOR, PATTERN16, BULK_MEMORY) and parent.inline_data) or
                    (entry.kind & (MATH | LDEXP | SINCOS) and parent.inline_fp)):
                self.routes[index] = parent._route(entry.kind)
                table[index] = Entry(entry.function, 0, entry.kind, entry.reg)
                self.entries[index] = parent.vm.imports[self.base+8*index][1:]
        transfers = self.unfair | self.patterns | self.vectors | self.bulk | self.dispose
        self.shared_only = transfers | self.locks | self.clocks | self.notify
        self.writes = transfers | {i for i in self.clocks if table[i].kind in (WALL_TIME, TIME_SPEC)}
        self.counted = self.clocks | self.patterns | self.bulk | self.notify | self.dispose
        self.prototype = bytes(table)
        # A live caller may change locks, object slots, active keys, and
        # byref tables. A side CPU must not read or publish any of them.
        for index in self.locks | self.unfair | self.notify | self.dispose:
            table[index].kind = 0
        self.compute_prototype = bytes(table)
        self.cosine = parent.state.cosine

    def byref_snapshot(self, vm):
        if self.dispose:
            # Only the parent can allocate a forwarding cell or perform
            # final disposal. All lanes share the same temporary counts.
            cells = vm.callbacks.byrefs
            if cells and len(cells) <= 128:
                words = [len(cells)]
                for p, n in cells.items():
                    if not (0 < p < 1 << 64 and 0 < n < 1 << 63):
                        return
                    words.extend((p, n))
                return (Q*len(words))(*words)

    def waiting_conditions(self, scheduler):
        if self.notify:
            # Waiting always traps before unlocking. Membership and timeout
            # flags therefore stay frozen while the shared CPUs execute.
            waiting = {}
            for t in scheduler.threads.values():
                w = t.wait
                if w and w[0] == 'cond':
                    key = w[1]
                    if key & 3 or not 0 < key < 1 << 64:
                        return
                    timed = len(w) > 3 and w[3] is not None
                    waiting[key] = waiting.get(key, key) | int(timed)
            n = len(waiting)
            if not n:
                return (Q*1)(0)
            if n <= 128:
                # Read-only keys, then an atomic tail and 128 ordered records.
                return (Q*(n+130))(n, *waiting.values())

    def deliver_notifications(self, scheduler, waiting):
        if waiting is None or not waiting[0]:
            return
        tail = 1 + waiting[0]
        n = waiting[tail]
        for i in range(1, n+1):
            word = waiting[tail+i]
            scheduler._notify_condition(word & ~1, word & 1)
        self.queued_notifications += n

    def compute_worker(self, thread, scheduler):
        pthread = thread.pthread if scheduler.publish_tsd else thread.ident
        dispatch = Dispatch(self, thread.ident, pthread, compute=True)
        dispatch.transfers = bool(self.writes)
        if self.allow_data:
            if scheduler.publish_tsd and thread.tsd:
                dispatch.state.tsd = thread.tsd
                dispatch.state.tsd_keys = (ct.c_ubyte*512).from_buffer_copy(scheduler.active_keys)
            slots = getattr(thread, '_tlv_cache', None)
            if slots is not None:
                dispatch.state.tlv = TLVTable.from_buffer_copy(slots)
        return dispatch

    def worker(self, thread, scheduler, *, shared=False, waiting=None):
        if thread.pending_return and not shared:
            return None
        pthread = thread.pthread if scheduler.publish_tsd else thread.ident
        dispatch = Dispatch(self, thread.ident, pthread)
        if thread.pending_return:
            # The ARC handoff is thread-local. This CPU may execute ordinary
            # instructions but must stop before its very next import. Keep the
            # original pending token on the parent for the eventual claim.
            dispatch.state.enabled = 0
            return dispatch
        if shared and waiting is not None:
            dispatch.state.waiting_conditions = waiting
        if shared and self.allow_pools:
            # Read the current guards on every submission. New class methods
            # invalidate them before another group can run. Only the cursor is
            # mutable across lanes. All other heap metadata stays private.
            gate = scheduler.vm.native_gate
            if gate.resource_methods is not None:
                dispatch.state.resources = gate.state.resources
            if gate.heap_queries is not None:
                # Frozen until every worker has stopped. Counts stay private.
                dispatch.state.heap = gate.state.heap
            if gate.state.pools:
                from native_arena import State
                source, arena = gate.pools, gate.arena.state
                run = dispatch.pools = PoolRun(receiver=source.receiver, alloc=source.alloc,
                                               init=source.init, release=source.release,
                                               cursor=ct.addressof(arena) + State.top.offset,
                                               end=arena.end, limit=arena.limit)
                if gate.pass_table is not None:
                    dispatch.passes = PassRun(table=gate.passes.table)
                    run.passes = ct.pointer(dispatch.passes)
                if gate.command_template and self.allow_data:
                    run.command_class, run.command_ops[:] = gate.command_template
                if thread.render_target and self.allow_data:
                    dispatch.render = gate.worker_render(thread)
                    if dispatch.render:
                        run.render = ct.pointer(dispatch.render[0])
                        dispatch.render_stack = thread.stack, thread.size
                dispatch.stack = scheduler.vm.pools if thread is scheduler.current else thread.pools
                run.outer = gate.empty_pool(dispatch.stack)
                dispatch.state.pools = ct.pointer(run)
        dispatch.transfers = bool(shared and (self.writes or dispatch.render
                                              or dispatch.pools and dispatch.pools.command_class))
        if shared and (self.locks or self.unfair):
            from lock_owners import LockOwners, RWSlots
            if self.unfair:
                from audio_abi import AudioABI
                audio = getattr(scheduler.vm, 'audio', None)
                if type(audio) is AudioABI and isinstance(audio.locks, LockOwners):
                    dispatch.state.unfair_slots = audio.locks.slots
            if isinstance(scheduler.mutex, LockOwners):
                dispatch.state.mutex_slots = scheduler.mutex.slots
            if isinstance(scheduler.rw_slots, RWSlots):
                dispatch.state.rw_slots = scheduler.rw_slots.words
        if not shared:
            # Speculative slices may need replay. Never publish a lock
            # update, elapsed time or a full vector from an isolated snapshot.
            for index in self.shared_only:
                dispatch.entries[index].kind = 0
        if self.allow_data:
            # Only the parked parent edits these lookup tables. Shared
            # workers still access TSD values through checked guest memory.
            # Speculative snapshots keep their private metadata.
            if scheduler.publish_tsd and thread.tsd:
                dispatch.state.tsd = thread.tsd
                keys = scheduler.active_keys
                dispatch.state.tsd_keys = keys if shared else (ct.c_ubyte*512).from_buffer_copy(keys)
            slots = getattr(thread, '_tlv_cache', None)
            if slots is not None:
                dispatch.state.tlv = slots if shared else TLVTable.from_buffer_copy(slots)
        return dispatch


class WorkerHook:
    """One lifetime per worker CPU, with fresh state for each invocation."""

    def __init__(self, uc, spec, *, lane=None):
        self.current = None
        self.lane = lane
        self.state = Gate() if lane is None else lane.gate
        # Worker routes only check the draw limit. Keep one disabled journal
        # on each engine and never lend a live parent draw run to a worker.
        self.empty_draws = ct.pointer(DrawRun())
        # Deferred hook deletion would leave two interrupt hooks in the
        # next slice. A single stable C cookie keeps inline dispatch active.
        if lane is None:
            callback = uccallback(uc, ct.CFUNCTYPE(None, P, U, P))
            self.callback = callback(self.interrupt)
        else:
            self.callback = lane.callback
        handle = ct.c_size_t()
        rc = uclib.uc_hook_add(uc._uch, ct.byref(handle), u.UC_HOOK_INTR,
                               ct.cast(self.callback, P), ct.byref(self.state), 1, 0)
        if rc:
            raise u.UcError(rc)
        if uclib.congeal_imports_v1(uc._uch, handle, spec.base, spec.count,
                                    ct.cast(spec.dll.try_import, P)):
            fp = getattr(uclib, 'congeal_import_fp_v1', None)
            if fp:
                fp(uc._uch, handle, ct.cast(spec.dll.try_fp, P))
            if spec.allow_data:
                uclib.congeal_import_data_v1(uc._uch, handle, ct.cast(spec.dll.try_data, P))
            route = getattr(uclib, 'congeal_import_routes_v1', None)
            if route:
                route(uc._uch, handle, spec.routes, spec.count)

    def interrupt(self, uc, number, opaque):
        self.current.interrupt(uc, number, opaque)


class Dispatch:
    def __init__(self, spec, ident, pthread, *, compute=False):
        self.spec = spec
        self.pools = self.render = self.passes = self.placements = None
        self.entries = (Entry*spec.count).from_buffer_copy(spec.compute_prototype if compute else spec.prototype)
        self.state = Gate(entries=self.entries, count=spec.count, gate=spec.base, enabled=1,
                          cosine=spec.cosine, thread=ident, pthread=pthread)
        self.failed = self.trapped = self.transfers = False

    def allow_placements(self, budget):
        if self.pools and self.state.heap and self.state.resources:
            self.placements = PlacementRun(budget=ct.pointer(budget))
            self.pools.placements = ct.pointer(self.placements)

    def attach(self, hook, local, worker):
        self.worker = worker
        self.state.draws = hook.empty_draws
        if self.state.tsd or self.state.tlv or self.transfers:
            # The data predicate requires an owner table. Never expose real
            # resource slots. No ownership operation exists in this table.
            if not hasattr(local, 'empty_ownership'):
                local.empty_ownership = Ownership()
            if self.render:
                local.empty_ownership.stack, local.empty_ownership.stack_size = self.render_stack
            self.state.ownership = ct.pointer(local.empty_ownership)
        # The Dispatch keeps all tables alive through the native call.
        hook.current = self
        ct.memmove(ct.byref(hook.state), ct.byref(self.state), ct.sizeof(Gate))

    def detach(self, hook):
        ct.memmove(ct.byref(self.state), ct.byref(hook.state), ct.sizeof(Gate))
        ct.memset(ct.byref(hook.state), 0, ct.sizeof(Gate))
        hook.current = self.worker = None
        self.state.ownership = None
        self.state.draws = None
        self.state.tsd_keys = None
        self.state.tlv = None

    def materialize(self, uc, index):
        # Native checked transfers do not create mappings. On the first
        # miss, load only the page for a live key or an already initialized
        # TLV descriptor. Retry once on the worker. Changed offsets, invalid
        # keys, read-only mappings and missing pages keep the serial path.
        if not self.state.enabled or self.spec.routes[index] != 2 or index in self.spec.writes:
            return False
        arg = uc.reg_read(X0)
        state = self.state
        if self.entries[index].kind == TSD:
            if not (state.tsd and 256 <= arg < 768 and state.tsd_keys[arg-256]):
                return False
            address = state.tsd + arg*8
        elif state.tlv and arg and state.tlv[3*((arg >> 3) & (TLV_SLOTS-1))] == arg:
            address = arg + 16
        else:
            return False
        return self.worker.map_word(uc, address)

    def interrupt(self, uc, number, opaque):
        # Failed predicate. Resume on the canonical machine at the original
        # SVC, never at the RET following the instruction. A raw trap
        # abandons an isolated snapshot or fails the shared execution.
        pc = uc.reg_read(PC) - 4
        offset = pc - self.spec.base
        if number == 2 and 0 <= offset < len(self.spec.code) and offset % 8 == 0:
            uc.reg_write(PC, pc)
            if self.materialize(uc, offset//8):
                return
            self.trapped = True
        else:
            self.failed = True
        uc.emu_stop()

    def calls(self):
        state = self.state
        pools = self.pools.messages + self.pools.functions + self.pools.sends if self.pools else 0
        if self.passes:
            pools += self.passes.used
        if self.placements:
            pools += self.placements.used
        if self.render:
            pools += self.render[0].message_count
        return (pools + state.heap_hits + state.resource_count + state.inline_math + state.identity_calls + state.tsd_calls + state.inline_tlv +
                state.vector_calls + state.inline_calls + state.lock_calls + state.rw_calls +
                sum(self.entries[i].calls for i in self.spec.counted))

    def publish(self, vm):
        state = self.state
        total = self.calls()
        if not total:
            return 0
        host = vm.native_gate
        for index, name in self.spec.entries.items():
            calls = self.entries[index].calls
            if calls:
                vm.events[name] += calls
                if index in self.spec.dispose:
                    self.spec.dispose_calls += calls
                if index in self.spec.notify:
                    self.spec.notify_calls += calls
                if index in self.spec.bulk:
                    host.bulk_calls += calls
                    self.spec.bulk_calls += calls
                if index in self.spec.patterns:
                    host.pattern_calls += calls
                    self.spec.pattern_calls += calls
                if index in self.spec.clocks:
                    host.clock_calls += calls
                    self.spec.clock_calls += calls
                    if self.entries[index].kind == WALL_TIME:
                        vm.events['sys.116'] += calls
                        self.spec.wall_calls += calls
        ordered = self.pools is not None and bool(self.pools.cursor)
        if state.resource_count:
            count = state.resource_count
            links, queries, textures = host.publish_resource_sends(state, ordered=ordered)
            self.spec.texture_queries += textures
            self.spec.resource_calls += count - links - queries - textures
            self.spec.texture_links += links
            self.spec.storage_queries += queries
        if state.heap_hits:
            host.publish_heap_queries(state.heap_hits, ordered=ordered)
            self.spec.heap_calls += state.heap_hits
        if self.placements and self.placements.used:
            host.publish_placements(self.placements)
            self.spec.placement_calls += self.placements.used
        if self.render and self.render[0].used:
            self.spec.render_sends += self.render[0].message_count
            host.publish_bindings(*self.render)
        if self.passes and self.passes.used:
            self.spec.pass_sends += self.passes.used
            host.publish_passes(self.passes, worker=True)
        if self.pools and self.pools.sends:
            host.publish_command(self.pools)
            self.spec.descriptors += 1
            self.spec.descriptor_calls += self.pools.sends
        if self.pools and (self.pools.count or self.pools.used):
            run = self.pools
            closed = run.closed
            host.publish_pools(run, self.stack, state)
            self.spec.empty_pools += closed
            host.pools.messages += run.messages
            host.pools.functions += run.functions
            self.spec.pool_calls += run.messages + run.functions
            host.state.inline_calls += run.messages + run.functions
        if state.inline_calls:
            # Only nil sends contribute to this counter in a worker. Events
            # were published above, so advance the parent's baseline too.
            self.spec.nil_calls += state.inline_calls
            host.state.inline_calls += state.inline_calls
            host.state.nil_messages += state.nil_messages
            host.nil_messages += state.nil_messages
            host.nil_arc_calls += state.inline_calls - state.nil_messages
            host.objc_calls += state.inline_calls
        host.math_calls += state.inline_math
        host.state.inline_math += state.inline_math
        host.state.identity_calls += state.identity_calls
        host.state.tsd_calls += state.tsd_calls
        host.state.inline_tlv += state.inline_tlv
        host.state.vector_calls += state.vector_calls
        host.state.lock_calls += state.lock_calls
        host.state.rw_calls += state.rw_calls
        host.state.unfair_calls += state.unfair_calls
        self.spec.unfair_calls += state.unfair_calls
        self.spec.lock_calls += state.lock_calls - state.unfair_calls
        self.spec.rw_calls += state.rw_calls
        self.spec.joined_readers += state.joined_readers
        return total
