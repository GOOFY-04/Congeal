"""Bounded queries over the current engine's ordered guest mappings."""
import ctypes as ct

import unicorn as u
from unicorn.unicorn_py3.unicorn import uclib


_query = getattr(uclib, 'congeal_regions_v1', None)
if _query is not None:
    _query.argtypes = [ct.c_void_p, ct.c_uint64, ct.c_uint64,
                       ct.POINTER(ct.c_uint64), ct.c_uint]
    _query.restype = ct.c_int

_Small = ct.c_uint64 * (3*8)


def intersecting(uc, start, limit):
    """Snapshot original inclusive regions intersecting [start, limit).

    Callers may unmap a row while iterating. Retain a private copy of the
    whole result and never cache a pointer into the engine's mutable map.
    """
    if start >= limit:
        return []
    if _query and 0 <= start < limit < 1 << 64 and isinstance(uc, u.Uc):
        rows = _Small()
        n = _query(uc._uch, start, limit, rows, 8)
        if 8 < n <= 4096:
            rows = (ct.c_uint64 * (3*n))()
            n = _query(uc._uch, start, limit, rows, n)
        if 0 <= n <= len(rows)//3:
            return [(rows[i], rows[i+1], rows[i+2]) for i in range(0, 3*n, 3)]
    return sorted(row for row in uc.mem_regions() if row[0] < limit and row[1] >= start)
