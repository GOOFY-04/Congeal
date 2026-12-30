"""Guest nanosecond clocks. Preserve the distinction between uptime and UTC."""
import ctypes as ct
import os
import time

# On older CPython for Windows, monotonic_ns and time_ns can both tick
# at 64 Hz. QueryPerformanceCounter measures short intervals correctly.
uptime_ns = time.perf_counter_ns
resolution_ns = max(1, round(time.get_clock_info('perf_counter').resolution * 1e9))
realtime_ns = time.time_ns
utc_resolution_ns = max(1, round(time.get_clock_info('time').resolution * 1e9))

if os.name == 'nt':
    _precise = ct.windll.kernel32.GetSystemTimePreciseAsFileTime
    _precise.argtypes = [ct.POINTER(ct.c_uint64)]
    _precise.restype = None
    utc_resolution_ns = 100

    def realtime_ns():
        stamp = ct.c_uint64()
        _precise(ct.byref(stamp))
        return (stamp.value - 116444736000000000)*100


windows_utc = realtime_ns if os.name == 'nt' else None


def counter_scale():
    """Nanoseconds per Windows tick, only for an exact match to guest uptime."""
    if os.name != 'nt' or uptime_ns is not time.perf_counter_ns:
        return 0
    kernel = ct.windll.kernel32
    rate, stamp = ct.c_int64(), ct.c_int64()
    if not kernel.QueryPerformanceFrequency(ct.byref(rate)) or rate.value <= 0:
        return 0
    scale, remainder = divmod(1_000_000_000, rate.value)
    if remainder:
        return 0
    # Older interpreters may subtract a process-specific offset. Raw ticks
    # must lie between two ordinary calls in the guest's existing epoch.
    before = uptime_ns()
    if not kernel.QueryPerformanceCounter(ct.byref(stamp)):
        return 0
    return scale if before <= stamp.value * scale <= uptime_ns() else 0


# Dispatch time points use the same 1:1 Mach timebase as posix_abi. Wall
# deadlines encode negative UTC nanoseconds. Continuous time sets bit 63.
FOREVER = (1 << 64) - 1
WALL_NOW = FOREVER - 1
CONTINUOUS = 1 << 63
MAX_TICKS = (1 << 62) - 1


def signed64(value):
    return (value & (CONTINUOUS - 1)) - (value & CONTINUOUS)


def dispatch_walltime(epoch_ns, delta):
    value = (realtime_ns() if epoch_ns is None else epoch_ns) + signed64(delta)
    if value <= 1:
        return WALL_NOW if signed64(delta) < 0 else FOREVER
    return (-value) & FOREVER if value < MAX_TICKS else FOREVER


def dispatch_time(point, delta):
    if point == FOREVER:
        return FOREVER
    if point >> 62 == 3:
        return dispatch_walltime(None if point == WALL_NOW else -signed64(point), delta)
    value = point & (CONTINUOUS - 1)
    if value > MAX_TICKS:
        return FOREVER
    value = (value or uptime_ns()) + signed64(delta)
    if value >= MAX_TICKS:
        return FOREVER
    return (point & CONTINUOUS) | max(1, value)


def semaphore_expiry(point):
    """Convert once to uptime for a relative wait, preserving NOW and FOREVER."""
    if point == FOREVER:
        return None
    if point == WALL_NOW:
        return 0
    if point >> 62 == 3:
        value = -signed64(point)
        return uptime_ns() + max(0, value - realtime_ns()) if value <= MAX_TICKS else None
    value = point & (CONTINUOUS - 1)
    return value if value <= MAX_TICKS else None
