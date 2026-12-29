"""Sparse, non-executable anonymous Darwin mappings with MAP_NORESERVE."""
from dataclasses import dataclass

PAGE = 16384
CHUNK = 1 << 20
BASE = 0x30000000000  # after Swift markers, below unresolved import pages
END = 0x38000000000


@dataclass
class Span:
    start: int
    end: int
    prot: int


class SparseVM:
    def __init__(self, system, limit, *, prepare_reuse=False):
        self.system = system
        self.limit = min(END-BASE, limit)
        self.spans = []
        self.reserved = self.peak = self.resident = self.live = 0
        self.prepare_reuse = prepare_reuse
        self.reuse_maps = self.reuse_bytes = self.reuse_skipped = 0

    def attach(self, uc):
        # Host service calls use Unicorn's API, which does not trigger its
        # unmapped-access hooks. Retry a first touch once, only on a hole in
        # a validated guest reservation. Keep ordinary engines unchanged.
        from unicorn import UcError, UC_ERR_READ_UNMAPPED, UC_ERR_WRITE_UNMAPPED
        read, write = uc.mem_read, uc.mem_write

        def sparse_read(address, size):
            try:
                return read(address, size)
            except UcError as exc:
                if exc.errno != UC_ERR_READ_UNMAPPED or not self.touch(address, size, 1):
                    raise
                return read(address, size)

        def sparse_write(address, data):
            if BASE <= address < END and data and not self.touch(address, len(data), 2):
                raise UcError(UC_ERR_WRITE_UNMAPPED)
            return write(address, data)

        uc.mem_read, uc.mem_write = sparse_read, sparse_write

    def reserve(self, length, prot):
        length = (length+PAGE-1) & -PAGE
        if length <= 0 or prot & ~3:
            return self.system.fail(22)
        if len(self.spans) >= 4096 or length+self.reserved > self.limit:
            return self.system.fail(12)
        base = BASE
        for span in self.spans:
            if base + length <= span.start:
                break
            base = span.end
        if base+length > END:
            return self.system.fail(12)
        self.spans.append(Span(base, base+length, prot))
        self.spans.sort(key=lambda s: s.start)
        self.reserved += length
        self.peak = max(self.reserved, self.peak)
        return base

    def contains(self, address, size):
        return BASE <= address < END and 0 < size <= END-address

    def touch(self, address, size, required):
        if not self.contains(address, size) or size > 64 << 20:
            return False
        end = address+size
        cursor = address
        plan = []
        for span in self.spans:
            if span.end <= cursor:
                continue
            if span.start > cursor or span.prot & required != required:
                return False
            stop = min(end, span.end)
            first = max(span.start, cursor & -CHUNK)
            last = min(span.end, (stop+CHUNK-1) & -CHUNK)
            plan.extend((lo, hi, span.prot) for lo, hi, present in self.system._backing(first, last)
                        if not present)
            cursor = stop
            if stop == end:
                break
        if cursor != end:
            return False
        system = self.system
        needed = sum(b-a for a,b,_ in plan)
        if system.map_live + needed > system.map_limit:
            return False
        for lo, hi, prot in plan:
            system.vm.uc.mem_map(lo, hi-lo, prot)
            self.live += hi-lo
            self.resident = max(self.resident, self.live)
            system.map_live += hi-lo
            system.map_peak = max(system.map_peak, system.map_live)
        return True

    def advise(self, address, length, advice):
        if address % PAGE or not self.contains(address, length) or advice not in (0, 1, 2, 3, 4, 5, 7, 8):
            return self.system.fail(22)
        end = address + ((length+PAGE-1) & -PAGE)
        if sum(max(0, min(x.end, end) - max(x.start, address)) for x in self.spans) != end-address:
            return self.system.fail(12)
        if advice in (5, 7):  # MADV_FREE, MADV_FREE_REUSABLE
            self._discard(address, end)
        elif advice == 8 and self.prepare_reuse:  # MADV_FREE_REUSE
            # The parent is stopped at an explicit reuse hint. Prepare the
            # same backing a subsequent first write would have requested,
            # before a worker can start a compound store into the range.
            # This is advisory. Never change permissions, zero existing
            # bytes or fail the caller if a hint cannot be satisfied.
            before = self.live
            if end-address > 16*CHUNK or not self.touch(address, end-address, 3):
                self.reuse_skipped += 1
            elif self.live > before:
                self.reuse_maps += 1
                self.reuse_bytes += self.live-before
        return 0

    def _discard(self, address, end):
        for lo, hi, present in self.system._backing(address, end):
            if present:
                self.system.vm.uc.mem_unmap(lo, hi-lo)
                self.live -= hi-lo
                self.system.map_live -= hi-lo

    def change(self, address, length, prot=None):
        s = self.system
        length = (length+PAGE-1) & -PAGE
        if address % PAGE or not self.contains(address, length):
            return s.fail(22)
        if prot is not None and prot & ~3:
            return s.fail(13)
        end = address + length
        covered = 0
        plan = []
        for span in self.spans:
            if span.end <= address or span.start >= end:
                plan.append(span)
                continue
            left, right = max(span.start, address), min(span.end, end)
            covered += right-left
            if span.start < left:
                plan.append(Span(span.start, left, span.prot))
            if prot is not None:
                plan.append(Span(left, right, prot))
            if span.end > right:
                plan.append(Span(right, span.end, span.prot))
        if covered != length or len(plan) > 4096:
            return s.fail(12)
        if prot is None:
            self._discard(address, end)
            self.reserved -= length
        else:
            for lo, hi, present in s._backing(address, end):
                if present:
                    s.vm.uc.mem_protect(lo, hi-lo, prot)
        self.spans = []
        for span in plan:
            if self.spans and self.spans[-1].end == span.start and self.spans[-1].prot == span.prot:
                self.spans[-1].end = span.end
            else:
                self.spans.append(span)
        return 0
