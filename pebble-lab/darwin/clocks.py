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
