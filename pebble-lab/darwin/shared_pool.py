"""Submit a whole group of stopped ARM64 engines to native Windows workers.

The scheduler owns every buffer and context. Native groups and caller
windows always join before the scheduler publishes a context. Private
lanes use only native callbacks, including
a private interrupt hook that records an SVC and stops at its boundary.
"""
import ctypes as ct
import weakref

import unicorn as u
from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_X0 as X0
from unicorn.unicorn_py3.unicorn import uclib

from image import require
from host_cpu import place_worker, worker_sets
from native_gate import Gate
from runtime import GATE
from slice_clock import State, build, publish_bounds


P, Q, U, I = ct.c_void_p, ct.c_uint64, ct.c_uint32, ct.c_int


class Trap(ct.Structure):
    _fields_ = [('engine', P), ('stop', P), ('armed', U), ('trapped', U), ('number', U), ('status', I)]


class Cookie(ct.Structure):
    _fields_ = [('trap', Trap), ('gate', Gate)]


class API(ct.Structure):
    _fields_ = [('restore', P), ('save', P), ('read', P), ('start', P), ('pc', I)]


class Lane(ct.Structure):
    _fields_ = [('engine', P), ('context', P), ('clock', P), ('trap', P),
                ('pc', Q), ('stop', Q), ('micros', Q), ('begin', Q), ('end', Q),
                ('cpu_ns', Q), ('status', I)]


class Refresh(ct.Structure):
    _fields_ = [('refresh', P), ('parent', P), ('generation', Q), ('gate', Q),
                ('buffers', ct.POINTER(Q)), ('rows', U), ('engines', P*8),
                ('passed', I*8), ('begin', Q*8), ('end', Q*8)]


class CommandWait(ct.Structure):
    _fields_ = [('wait', P), ('command', P), ('guard', P), ('begin', ct.c_int64),
                ('end', ct.c_int64), ('first_access', ct.c_int64*8), ('called', I), ('success', I)]


def enable_caller(uc):
    """Opt a fresh canonical engine into MTTCG atomics for its lifetime."""
    api = getattr(uclib, 'congeal_caller_v1', None)
    if not api or not hasattr(uclib, 'congeal_window_v1'):
        return False
    api.argtypes, api.restype = [P], I
    return bool(api(uc._uch))


class ServiceWindow(ct.Structure):
    _fields_ = [('set', P), ('parent', P), ('views', P*8), ('pool', P),
                ('count', U), ('next', U), ('stop', I), ('live', I), ('success', I),
                ('barrier', I), ('begin', ct.c_int64), ('end', ct.c_int64)]

    def __init__(self, scheduler, pc, stop, micros):
        super().__init__(ct.cast(uclib.congeal_window_v1, P), scheduler.vm.uc._uch)
        self.scheduler, self.pc, self.until, self.micros = scheduler, pc, stop, micros

    def drain(self):
        if self.live:
            self.dll.congeal_window_drain(ct.byref(self))

    def run(self, pool, count):
        s, lib, ref = self.scheduler, pool.dll, ct.byref(self)
        self.dll = lib
        self.hz = pool.hz
        gate = s.vm.native_gate
        require(not getattr(gate, 'window', None), 'nested shared ARM64 service window')
        api = lib.congeal_window_finish
        # From start to finish the caller owns the window and all attached
        # hooks. The finally path also covers a failing host import.
        try:
            ok = lib.congeal_window_start(pool.handle, pool.lanes, count, ref, ct.sizeof(self))
            require(ok == 1, 'failed to start shared ARM64 service window')
            gate.window = self
            s.clock.run(s.vm.uc, self.pc, self.until, self.micros, hints=True)
        finally:
            if self.pool:
                joined = api(ref, pool.lanes)
                gate.window = None
                require(joined, 'failed to join shared ARM64 service window')
        self.start_ns = self.begin * 10**9 // self.hz
        self.end_ns = self.end * 10**9 // self.hz


class NativePool:
    """One private Windows pool, reused until the guest scheduler closes."""

    def __init__(self, count):
        self.handle = None
        self.rounds = self.traps = 0
        self.guarded = getattr(uclib, 'congeal_wait_guard_v1', None)
        self.refresh_api = getattr(uclib, 'congeal_refresh_v1', None)
        self.refreshes = self.refresh_views = self.refresh_ns = self.refresh_overlap_ns = 0
        self.lanes = (Lane*count)()
        self.dll = lib = ct.CDLL(str(build()))
        lib.congeal_lanes_open.restype = P
        lib.congeal_lanes_open.argtypes = [U, P, ct.c_size_t, ct.c_size_t, ct.c_size_t,
                                           ct.c_size_t, ct.POINTER(ct.c_int64)]
        lib.congeal_lanes_run.restype = I
        lib.congeal_lanes_run.argtypes = [P, ct.POINTER(Lane), U]
        lib.congeal_lanes_wait.restype = I
        lib.congeal_lanes_wait.argtypes = [P, ct.POINTER(Lane), U, ct.POINTER(CommandWait), ct.c_size_t]
        lib.congeal_window_start.restype = I
        lib.congeal_window_start.argtypes = [P, ct.POINTER(Lane), U, ct.POINTER(ServiceWindow), ct.c_size_t]
        lib.congeal_window_drain.restype = None
        lib.congeal_window_drain.argtypes = [ct.POINTER(ServiceWindow)]
        lib.congeal_window_finish.restype = I
        lib.congeal_window_finish.argtypes = [ct.POINTER(ServiceWindow), ct.POINTER(Lane)]
        lib.congeal_lanes_refresh.restype = I
        lib.congeal_lanes_refresh.argtypes = [P, ct.POINTER(Refresh), U, U, ct.c_size_t]
        lib.congeal_lanes_close.restype = None
        lib.congeal_lanes_close.argtypes = [P]
        require(Cookie.gate.offset == ct.sizeof(Trap), 'unexpected shared worker cookie alignment')
        api = API(ct.cast(uclib.uc_context_restore, P), ct.cast(uclib.uc_context_save, P),
                  ct.cast(uclib.uc_reg_read, P), ct.cast(uclib.uc_emu_start, P), PC)
        hz = ct.c_int64()
        self.handle = lib.congeal_lanes_open(count, ct.byref(api), ct.sizeof(api), ct.sizeof(Lane),
                                             ct.sizeof(Trap), ct.sizeof(State), ct.byref(hz))
        self.hz = hz.value
        self.placed = 0
        self.private_cpu_ns = [0] * (count - 1)
        if self.handle:
            self._release = weakref.finalize(self, lib.congeal_lanes_close, self.handle)
            thread = lib.congeal_lane_thread
            thread.argtypes, thread.restype = [P, U], P
            plan = worker_sets()
            if plan:
                for index in range(1, count):
                    handle = thread(self.handle, index)
                    if handle and place_worker(plan, handle):
                        self.placed += 1

    def refresh(self, views, first, limit, generation, buffers):
        # Only the new API is read-only on the parent. Earlier versions
        # cache a translation during lookup and must stay serial.
        parent = views[first].parent
        job = Refresh(ct.cast(self.refresh_api, P), parent._uch, generation, GATE,
                      buffers, len(buffers)//3 if buffers is not None else 0)
        for i in range(first, limit):
            require(views[i].parent is parent, 'mismatched shared parents')
            job.engines[i] = views[i].uc._uch
        ok = self.dll.congeal_lanes_refresh(self.handle, ct.byref(job), first, limit, ct.sizeof(job))
        require(ok >= 0, 'failed to join worker view refresh')
        if not ok:
            return False
        self.refreshes += 1
        self.refresh_views += limit - first
        # Report overlapping refreshes separately from guest execution.
        active = last = overlap = 0
        events = []
        for i in range(first, limit):
            views[i].generation = generation
            events.extend(((job.begin[i], 1), (job.end[i], -1)))
        for stamp, delta in sorted(events):
            if active >= 2:
                overlap += stamp - last
            active += delta
            last = stamp
        self.refresh_ns += (max(job.end[first:limit])-min(job.begin[first:limit])) * 10**9 // self.hz
        self.refresh_overlap_ns += overlap * 10**9 // self.hz
        return True

    def worker_times(self):
        # Lane zero runs on the reporting thread. Sum the other threads'
        # whole lifetimes, including dispatch, instead of sampling short
        # slices individually at Windows' coarse CPU accounting resolution.
        if self.handle:
            times = ct.WinDLL('kernel32').GetThreadTimes
            times.argtypes, times.restype = [P] + [ct.POINTER(Q)] * 4, I
            fields = [Q() for _ in range(4)]
            for i in range(len(self.private_cpu_ns)):
                handle = self.dll.congeal_lane_thread(self.handle, i + 1)
                if handle and times(handle, *fields):
                    self.private_cpu_ns[i] = 100 * (fields[2].value + fields[3].value)
        return self.private_cpu_ns.copy()

    def close(self):
        if self.handle:
            self.worker_times()
            self._release()
            self.handle = None

    def cookie(self, uc):
        data = Cookie(Trap(uc._uch, ct.cast(uclib.uc_emu_stop, P)))
        data.callback = self.dll.congeal_lane_intr
        return data

    def run(self, requests, stop, micros, outcome, submission=None, *, caller=None):
        base = int(submission is not None or caller is not None)
        require(self.handle and 2 <= len(requests)+base <= len(self.lanes), 'invalid shared worker pool')
        previous = []
        try:
            for i, (view, ctx, pc, resume, dispatch, limits) in enumerate(requests):
                uc, clock, hook = view.uc, view.clock, view.hook
                if resume is not None:
                    ctx.reg_write(X0, resume)
                if limits:
                    publish_bounds(uc, GATE+0xb000, *limits)
                clock.quota[0] = 32 if clock.hints else 0
                self.lanes[i] = Lane(uc._uch, ctx.context, ct.addressof(clock.state),
                                     ct.addressof(hook.lane.trap), pc, stop, micros)
                dispatch.attach(hook, view, view)
                previous.append((clock.blocks, clock.yields))
            if caller is not None:
                caller.run(self, len(requests))
                ok = 1
            elif submission is None:
                ok = self.dll.congeal_lanes_run(self.handle, self.lanes, len(requests))
            else:
                guard = submission.guard
                ok = self.dll.congeal_lanes_wait(self.handle, self.lanes, len(requests),
                                                   ct.byref(guard), ct.sizeof(guard))
                if guard.called:
                    submission.checked(self.hz)
            require(ok, 'failed to submit shared ARM64 worker group')
        finally:
            for view, _, _, _, dispatch, _ in requests:
                if view.hook.current is dispatch:
                    dispatch.detach(view.hook)

        if not base:
            self.rounds += 1
        rows = []
        for i, (view, ctx, _, _, dispatch, _) in enumerate(requests):
            lane, trap = self.lanes[i], view.hook.lane.trap
            fault = None
            if lane.status > 0:
                from shared_workers import pending_access
                fault = pending_access(view, lane.status)
                # No interrupt can accompany a resumable data fault. Save
                # the precise registers after all native lanes have joined.
                require(not trap.trapped and not trap.status and not trap.armed and
                        not view.clock.state.status and not view.clock.state.stopped_at,
                        'inconsistent shared data fault')
                view.uc.context_update(ctx)
                lane.pc = ctx.reg_read(PC)
            require(lane.status >= 0 and not trap.armed and lane.end >= lane.begin,
                    'invalid shared ARM64 worker status')
            pc = lane.pc
            if trap.trapped:
                # The worker stopped *after* the SVC without performing the
                # service. Replay only the SVC on the canonical engine.
                pc -= 4
                offset = pc - dispatch.spec.base
                require(trap.number == 2 and trap.trapped == 1 and offset % 8 == 0 and
                        0 <= offset < len(dispatch.spec.code), 'invalid shared ARM64 service trap')
                ctx.reg_write(PC, pc)
                dispatch.trapped = True
                if not base:
                    self.traps += 1
            if submission is not None:
                submission.sample(i, lane, self.hz)
            blocks, hints = previous[i]
            rows.append(outcome(ctx, pc, lane.begin*10**9//self.hz, lane.end*10**9//self.hz,
                                lane.cpu_ns, view.clock.blocks-blocks, dispatch, view.clock.yields-hints, fault))
        return rows
