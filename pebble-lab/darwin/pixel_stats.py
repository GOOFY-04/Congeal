"""Optional CPU-only readback statistics for host validation."""
import ctypes as ct
import hashlib
from pathlib import Path


class BgraStats:
    def __init__(self):
        from host_tools import build_helper
        dll = build_helper(Path(__file__).with_name('pixel_stats.c'))
        self.sha256 = hashlib.sha256(dll.read_bytes()).hexdigest()
        lib = ct.CDLL(str(dll))
        self._stats = lib.bgra_stats
        self._stats.argtypes = [ct.c_char_p, ct.c_size_t, *([ct.c_uint]*6), ct.POINTER(ct.c_uint32)]
        self._stats.restype = ct.c_int

    def __call__(self, pixels, size, region):
        if not isinstance(pixels, bytes):
            raise TypeError('expected immutable BGRA8 bytes')
        w, h = size
        x0, y0, x1, y1 = region
        if not (0 <= x0 < x1 <= w <= 16384 and 0 <= y0 < y1 <= h <= 16384):
            raise ValueError('invalid image bounds')
        out = (ct.c_uint32 * 2)()
        if not self._stats(pixels, len(pixels), w, h, x0, y0, x1, y1, out):
            raise ValueError('invalid BGRA8 readback')
        return tuple(out)
