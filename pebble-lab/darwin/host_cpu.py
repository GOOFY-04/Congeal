"""Optional Windows CPU Set preferences scoped to a single guest launch."""
from contextlib import contextmanager
from contextvars import ContextVar
import ctypes as ct
import struct

from image import require


# A native pool is created lazily inside the launch context. Nothing is
# inherited by unrelated host threads or by launches with no preference.
_worker_sets = ContextVar('congeal_cpu_sets', default=())


def topology(data, cores=None):
    """Return (group, processor) -> (set ID, efficiency class, available)."""
    result, ids = {}, set()
    pos = 0
    while pos < len(data):
        require(len(data)-pos >= 8, 'short CPU set record')
        size, kind = struct.unpack_from('<II', data, pos)
        require(8 <= size <= len(data)-pos, 'bad CPU set record length')
        if kind == 0:
            require(size >= 32, 'short CPU set information')
            ident, group, number, core, grade, flags = struct.unpack_from('<IHBB2xBB', data, pos+8)
            key = (group, number)
            require(number < 64 and key not in result and ident not in ids, 'invalid CPU set index')
            # Parked processors can wake. Reserved processors owned by
            # another process cannot be selected.
            result[key] = (ident, grade, not (flags & 2) or bool(flags & 4))
            ids.add(ident)
            if cores is not None:
                cores[ident] = group, core
        pos += size
    require(result, 'no Windows CPU sets')
    return result


class WindowsCPU:
    def __init__(self):
        k = ct.WinDLL('kernel32', use_last_error=True)
        p, u = ct.c_void_p, ct.c_uint32
        def api(name, *args):
            fn = getattr(k, name)
            fn.argtypes, fn.restype = args, ct.c_int
            return fn
        self.query = api('GetSystemCpuSetInformation', p, u, ct.POINTER(u), p, u)
        self.thread_sets = api('GetThreadSelectedCpuSets', p, p, u, ct.POINTER(u))
        self.process_sets = api('GetProcessDefaultCpuSets', p, p, u, ct.POINTER(u))
        self.affinity = api('GetThreadGroupAffinity', p, p)
        self.select = api('SetThreadSelectedCpuSets', p, p, u)
        self.thread, self.process = k.GetCurrentThread, k.GetCurrentProcess
        for f in (self.thread, self.process):
            f.argtypes, f.restype = (), p

    def read(self):
        size = ct.c_uint32()
        if self.query(None, 0, ct.byref(size), self.process(), 0) or ct.get_last_error() != 122:
            raise OSError('CPU set size unavailable')
        require(0 < size.value <= 1 << 20, 'invalid CPU set size')
        raw = ct.create_string_buffer(size.value)
        if not self.query(raw, len(raw), ct.byref(size), self.process(), 0):
            raise OSError('CPU set information unavailable')
        self.cores = {}
        return topology(raw.raw[:size.value], self.cores)

    def allowed(self, handle=None):
        # Never replace caller policy. The launcher can be embedded or run
        # inside a job that already has a CPU assignment.
        thread = self.thread() if handle is None else handle
        for query, target in ((self.thread_sets, thread), (self.process_sets, self.process())):
            count = ct.c_uint32()
            if not query(target, None, 0, ct.byref(count)):
                if ct.get_last_error() != 122:
                    raise OSError('CPU selection unavailable')
                return None
            if count.value:
                return None
        affinity = ct.create_string_buffer(16)  # GROUP_AFFINITY, x64
        if not self.affinity(thread, affinity):
            raise OSError('thread affinity unavailable')
        mask, group = struct.unpack_from('<QH', affinity)
        return group, mask

    def apply(self, ids, handle=None):
        values = (ct.c_uint32 * len(ids))(*ids) if ids else None
        if not self.select(self.thread() if handle is None else handle, values, len(ids)):
            raise OSError('thread CPU selection failed')


def worker_sets():
    return _worker_sets.get()


def place_worker(plan, handle=None, api_factory=WindowsCPU):
    """Apply a soft preference to a new private pool thread, once."""
    if not plan:
        return False
    try:
        api = api_factory()
        limits = api.allowed(handle)
        if limits is None:
            return False
        group, mask = limits
        ids = tuple(ident for g, n, ident in plan if g == group and (mask >> n) & 1)
        if ids:
            api.apply(ids, handle)
            return True
    except (AttributeError, OSError, ValueError):
        pass
    return False


@contextmanager
def placement(prefer, profile, api_factory=WindowsCPU, *, workers=1):
    """Apply soft placement for one launch only. No change on unsupported hosts."""
    if not (prefer or profile):
        token = _worker_sets.set(())
        try:
            yield None, None
        finally:
            _worker_sets.reset(token)
        return
    classes, selected, plan = {}, (), ()
    status = 'observe'
    try:
        api = api_factory()
        items = api.read()
        grades = {row[1] for row in items.values()}
        highest = max(grades)
        classes = {group*256 + number: int(grade == highest)
                   for (group, number), (_, grade, _) in items.items()}
        if prefer:
            if len(grades) == 1:
                status = 'uniform'
            elif (limits := api.allowed()) is None:
                status = 'inherited'
            else:
                group, mask = limits
                candidates = [(g, n, ident) for (g, n), (ident, grade, available) in items.items()
                              if g == group and (mask >> n) & 1 and available and grade == highest]
                extend = False
                if workers > 1:
                    # Leave scheduling headroom. Filling every performance
                    # core caused prolonged spin waits at guest barriers.
                    # Do not infer SMT siblings from processor number parity.
                    cores = getattr(api, 'cores', {})
                    distinct = {}
                    for item in sorted(candidates):
                        key = cores.get(item[2])
                        if key is not None:
                            distinct.setdefault(key, item)
                    if len(distinct) > workers:
                        candidates = list(distinct.values())
                        extend = True
                ids = tuple(item[2] for item in candidates)
                status = 'restricted'
                if ids:
                    api.apply(ids)
                    selected, status = ids, 'selected'
                    if extend:
                        plan = tuple(candidates)
    except (AttributeError, OSError, ValueError):
        status = 'unavailable'
    token = _worker_sets.set(plan)
    try:
        yield dict(requested=prefer, status=status, selected=len(selected)), classes
    finally:
        _worker_sets.reset(token)
        if selected:
            api.apply(())  # No previous explicit selection was present.


class WindowsQoS:
    """Only change the current thread's EXECUTION_SPEED preference."""
    def __init__(self):
        k = ct.WinDLL('kernel32', use_last_error=True)
        self.state = ct.c_uint32 * 3  # Version, ControlMask, StateMask
        def bind(name):
            fn = getattr(k, name)
            fn.argtypes = ct.c_void_p, ct.c_int, ct.POINTER(self.state), ct.c_uint32
            fn.restype = ct.c_int
            return fn
        self.get_thread = bind('GetThreadInformation')
        self.get_process = bind('GetProcessInformation')
        self.set_thread = bind('SetThreadInformation')
        self.thread, self.process = k.GetCurrentThread, k.GetCurrentProcess
        for fn in (self.thread, self.process):
            fn.argtypes, fn.restype = (), ct.c_void_p

    def read(self, process=False):
        # ThreadPowerThrottling = 3, ProcessPowerThrottling = 4.
        get, handle, kind = (self.get_process, self.process(), 4) if process else (self.get_thread, self.thread(), 3)
        state = self.state(1, 0, 0)
        if not get(handle, kind, ct.byref(state), ct.sizeof(state)) or state[0] != 1:
            raise OSError('power preference unavailable')
        return state[1], state[2]

    def apply(self, values):
        state = self.state(1, *values)
        if not self.set_thread(self.thread(), 3, ct.byref(state), ct.sizeof(state)):
            raise OSError('thread power preference failed')


@contextmanager
def high_qos(requested, api_factory=WindowsQoS):
    """Keep explicit caller policy, including EcoQoS. No global power changes."""
    if not requested:
        yield None
        return
    changed = False
    try:
        try:
            api = api_factory()
            before = api.read()
            if before[0] & 1 or api.read(process=True)[0] & 1:
                status = 'inherited'
            else:
                # Preserve any other controls. Do not change process state.
                api.apply((before[0] | 1, before[1] & ~1))
                changed = True
                control, state = api.read()
                status = 'selected' if control & 1 and not state & 1 else 'unconfirmed'
        except (AttributeError, OSError):
            status = 'unconfirmed' if changed else 'unavailable'
        yield status
    finally:
        if changed:
            api.apply(before)
