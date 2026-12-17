"""Optional Windows CPU Set preference for the current emulation thread."""
from contextlib import contextmanager
import ctypes as ct
import struct

from image import require


def topology(data):
    """Return (group, processor) -> (set ID, efficiency class, available)."""
    result, ids = {}, set()
    pos = 0
    while pos < len(data):
        require(len(data)-pos >= 8, 'short CPU set record')
        size, kind = struct.unpack_from('<II', data, pos)
        require(8 <= size <= len(data)-pos, 'bad CPU set record length')
        if kind == 0:
            require(size >= 32, 'short CPU set information')
            ident, group, number, grade, flags = struct.unpack_from('<IHB3xBB', data, pos+8)
            key = (group, number)
            require(number < 64 and key not in result and ident not in ids, 'invalid CPU set index')
            # Parked processors can wake. Reserved processors owned by
            # another process cannot be selected.
            result[key] = (ident, grade, not (flags & 2) or bool(flags & 4))
            ids.add(ident)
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
        return topology(raw.raw[:size.value])

    def allowed(self):
        # Never replace caller policy. The launcher can be embedded or run
        # inside a job that already has a CPU assignment.
        for query, target in ((self.thread_sets, self.thread), (self.process_sets, self.process)):
            count = ct.c_uint32()
            if not query(target(), None, 0, ct.byref(count)):
                if ct.get_last_error() != 122:
                    raise OSError('CPU selection unavailable')
                return None
            if count.value:
                return None
        affinity = ct.create_string_buffer(16)  # GROUP_AFFINITY, x64
        if not self.affinity(self.thread(), affinity):
            raise OSError('thread affinity unavailable')
        mask, group = struct.unpack_from('<QH', affinity)
        return group, mask

    def apply(self, ids):
        values = (ct.c_uint32 * len(ids))(*ids) if ids else None
        if not self.select(self.thread(), values, len(ids)):
            raise OSError('thread CPU selection failed')


@contextmanager
def placement(prefer, profile, api_factory=WindowsCPU):
    """Apply soft placement for one launch only. No change on unsupported hosts."""
    if not (prefer or profile):
        yield None, None
        return
    classes, selected = {}, ()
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
                ids = tuple(ident for (g, n), (ident, grade, available) in items.items()
                            if g == group and (mask >> n) & 1 and available and grade == highest)
                status = 'restricted'
                if ids:
                    api.apply(ids)
                    selected, status = ids, 'selected'
    except (AttributeError, OSError, ValueError):
        status = 'unavailable'
    try:
        yield dict(requested=prefer, status=status, selected=len(selected)), classes
    finally:
        if selected:
            api.apply(())  # No previous explicit selection was present.
