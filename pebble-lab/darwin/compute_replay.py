"""Opt-in in-process differential check for bounded buffer-only GPU submissions.

Copy live allocations before the guest submit. Repeat its exact encoder stream on
independent buffers after the original completes, before releasing any resources.
Reports omit handles, inline bytes, shader libraries and buffer contents.
An optional private capture can retain small differing replay outputs.
"""
import ctypes as ct
from dataclasses import dataclass
import hashlib
import re
import time

from image import require
from readback import LIMIT, WIDTHS

DEFAULT_MIB = 512
MAX_MIB = 1024
MAX_BUFFERS = 256
MAX_SELECTORS = 16
MAX_MATCHES = 20
MAX_CHECKS = 64
CHUNK = 16 << 20
# Buffer-only blit and compute passes, including barriers and expanded ICBs.
OPS = {1, 2, 4, 5, 6, 11, 12, 13, 14, 17, 18, 19, 20, 21, 56}
REFERENCES = {5: ('a', 'b'), 6: ('a',), 12: ('a',), 20: ('a',)}


# Compare every record that could differ. Bytes outside the tested range
# already matched, including the entire tail of large working allocations.
# Do not sort arbitrary-size buffers or include application bytes in reports.
MAX_RECORD_WINDOW = 256 << 10


def prefix_length(size, last):
    """Keep the last differing byte plus at most 63 trailing bytes for a full record."""
    return min(size, min(last+1, MAX_RECORD_WINDOW) + max(WIDTHS) - 1)


def permutations(left, right, size, first, last):
    """Test whole-buffer, zero-origin record widths with exact multiplicity.

    left and right hold a bounded prefix. The caller has already compared
    the full logical buffer and supplies the inclusive first and last mismatch.
    A truncated final record or a change beyond the prefix is never accepted.
    """
    require(0 <= first <= last < size and prefix_length(size, last) <= len(left) == len(right)
            <= min(MAX_RECORD_WINDOW + max(WIDTHS) - 1, size), 'invalid replay record range')
    if last >= MAX_RECORD_WINDOW:
        return None
    result = []
    for width in WIDTHS:
        if size % width or size < width*2:
            continue
        start = first // width * width
        stop = (last // width + 1) * width
        # Keep up to 63 bytes past the boundary to finish a partial record.
        a, b = left[start:stop], right[start:stop]
        if len(a) >= 2*width and sorted(a[i:i+width] for i in range(0, len(a), width)) == sorted(
                b[i:i+width] for i in range(0, len(b), width)):
            result.append(width)
    return result


def budget(mib):
    require(type(mib) is int and 1 <= mib <= MAX_MIB, 'invalid compute replay budget')
    return mib << 20


def selectors(values, matches):
    require(type(matches) is int and 1 <= matches <= MAX_MATCHES, 'invalid compute replay match limit')
    require(values or matches == 1, 'replay matches require --replay-compute')
    require(len(values) <= MAX_SELECTORS, 'too many compute replay selectors')
    keys = []
    for value in values:
        require(isinstance(value, str), 'invalid compute replay selector')
        if re.fullmatch('[1-9][0-9]{0,8}', value):
            keys.append(int(value))
        else:
            require(re.fullmatch('[0-9a-fA-F]{64}', value), 'expected submission number or function SHA256')
            keys.append(value.lower())
    require(len(set(keys)) == len(keys), 'duplicate compute replay selector')
    require(sum(1 if type(k) is int else matches for k in keys) <= MAX_CHECKS, 'too many compute replays')
    return keys


class Selection:
    """A function selector counts appearances per process, independent of output."""
    def __init__(self, keys, matches, capture=None, mib=DEFAULT_MIB, *, records=False, prefixes=None):
        self.prefixes = prefixes
        self.records = records or prefixes is not None
        self.limit = budget(mib)
        self.capture = capture
        self.remaining = {k: 1 if type(k) is int else matches for k in keys}
        self.results = []

    def select(self, submission, launch):
        chosen = []
        for key in (submission, launch.get('functionSha256') if launch else None):
            if self.remaining.get(key):
                self.remaining[key] -= 1
                chosen.append(key)
        if chosen:
            result = dict(submission=submission, selectors=chosen, status='pending')
            self.results.append(result)
            return result
        return None


@dataclass(frozen=True)
class Buffer:
    handle: int
    size: int
    allocation: int
    kind: str


def resources(vm, commands, limit=DEFAULT_MIB << 20):
    """Use first-reference order and preserve aliasing in both directions of a copy."""
    handles = {}
    dispatch = False
    for r in commands:
        if r.op not in OPS:
            return 'unsupported-op', ()
        if r.op in (18, 19, 20):
            dispatch = True
        for name in REFERENCES.get(r.op, ()):
            handle = getattr(r, name)
            if handle:
                handles[handle] = None
    if not dispatch:
        return 'no-dispatch', ()
    if not handles:
        return 'no-buffers', ()
    if len(handles) > MAX_BUFFERS:
        return 'buffer-limit', ()
    api = vm.metal_abi
    total = 0
    for ptr, entry in api.buffers.items():
        for field in ('handle', 'staging'):
            handle = entry.get(field)
            if handle not in handles:
                continue
            if ptr in api.placements:
                return 'heap-alias', ()
            desc = vm.handle(ptr, 'MTLBuffer')
            size, allocation = desc['length'], entry['size']
            require(0 < size <= allocation and allocation % 4 == 0, 'invalid replay buffer size')
            kind = 'staging' if field == 'staging' else ('shared', 'managed', 'private')[desc['storageMode']]
            require(handles[handle] is None, 'ambiguous replay buffer owner')
            handles[handle] = Buffer(handle, size, allocation, kind)
            total += allocation
    if None in handles.values():
        return 'unknown-buffer', ()
    if total > limit:
        return 'byte-limit', ()
    return None, tuple(handles.values())


def substitute(record, mapping):
    # Inline data belongs to the retained encoder. The shadow copies use it
    # synchronously while it is still alive. Pipeline handles are immutable.
    copied = type(record).from_buffer_copy(record)
    for name in REFERENCES.get(record.op, ()):
        handle = getattr(record, name)
        if handle:
            setattr(copied, name, mapping[handle])
    return copied


def copy_record(src, dst, size, start=0, target=0):
    from metal_abi import Record
    copy = Record(op=5, a=src, b=dst)
    copy.args[:3] = start, target, size
    return copy


def bounds(left, right, offset):
    """First and last changed byte in an unequal, equally sized chunk."""
    start, end = 0, len(left) - 1
    while end - start > 0:
        mid = (start + end) // 2
        if left[start:mid+1] == right[start:mid+1]:
            start = mid + 1
        else:
            end = mid
    first = start
    end = len(left) - 1
    while start < end:
        mid = (start + end) // 2
        if left[mid+1:end+1] == right[mid+1:end+1]:
            end = mid
        else:
            start = mid + 1
    return first + offset, start + offset


class Replay:
    def __init__(self, vm, stack, device, queue, result, capture=None, *, records=False, prefixes=None):
        self.prefixes = prefixes
        self.records = records or prefixes is not None
        self.capture = capture
        self.vm, self.stack, self.device, self.queue = vm, stack, device, queue
        self.lib = vm.metal_abi.lib
        self.result = result
        self.mapping = {}
        self.work = self.transfers = 0

    def _new(self, size, storage):
        handle = self.vm.metal.checked(self.lib.rm_buffer(self.device, size, storage, None))
        self.stack.callback(self.vm.metal.destroy, handle)
        return handle

    def _submit(self, rows, *, blit=False):
        from metal_abi import Record, _completed, pack_records
        lib, checked = self.lib, self.vm.metal.checked
        if blit:
            rows = [Record(op=1), *rows, Record(op=4)]
        raw = pack_records(rows)
        cb = checked(lib.rm_record(self.queue, raw, len(raw)))
        try:
            checked(lib.rm_commit(cb, _completed, None))
            checked(lib.rm_wait(cb, False))
            require(lib.rm_status(cb) == 4, 'compute replay did not complete')
        finally:
            self.vm.metal.destroy(cb)
        if blit:
            self.transfers += 1
        else:
            self.work += 1

    def _compare(self, buf, *, output=None):
        """Hash and compare only logical bytes. The clones also preserve allocation padding."""
        left, right = hashlib.sha256(), hashlib.sha256()
        shadow = self.mapping[buf.handle]
        first = last = None
        prefix = None
        for pos in range(0, buf.size, self.chunk):
            count = min(buf.allocation - pos, self.chunk)
            self._submit([copy_record(buf.handle, self.staging, count, pos),
                          copy_record(shadow, self.staging, count, pos, self.chunk)], blit=True)
            size = min(buf.size - pos, self.chunk)
            a = ct.string_at(self.address, size)
            b = ct.string_at(self.address + self.chunk, size)
            left.update(a)
            right.update(b)
            if a != b:
                if output is not None and self.records and not pos:
                    n = MAX_RECORD_WINDOW + max(WIDTHS) - 1
                    prefix = a[:n], b[:n]
                begin, last = bounds(a, b, pos)
                if first is None:
                    first = begin
        if output is not None and self.records and first is not None:
            output['permutationWidths'] = (permutations(*prefix, buf.size, first, last)
                                           if last < MAX_RECORD_WINDOW else None)
            if self.prefixes is not None and last < MAX_RECORD_WINDOW:
                # The first chunk has already been staged. Keep both sides only
                # when the complete mismatch interval fits the diagnostic window.
                n = prefix_length(buf.size, last)
                for key, source in zip(('originalPrefixSha256', 'replayPrefixSha256'), prefix):
                    part = source[:n]
                    digest = hashlib.sha256(part).hexdigest()
                    self.prefixes.add(digest, n, lambda: part)
                    output[key] = digest
        if output is not None and self.capture is not None and first is not None:
            # A captured buffer fits in the first chunk. Only retain the
            # repeated result. Guest readbacks have a separate budget.
            require(buf.size > LIMIT or buf.size <= self.chunk, 'invalid replay capture size')
            self.capture.add(right.hexdigest(), buf.size, lambda: b)
        return left.hexdigest(), right.hexdigest(), first, last

    def prepare(self, records, uploads, limit):
        started = time.monotonic()
        reason, self.buffers = resources(self.vm, [*uploads, *records], limit)
        if reason:
            self.result.update(status='skipped', reason=reason)
            return False
        self.chunk = min(CHUNK, max(b.allocation for b in self.buffers))
        self.staging = self._new(self.chunk * 2, 0)
        self.address = self.vm.metal.checked(self.lib.rm_contents(self.staging))
        copies = []
        for buf in self.buffers:
            storage = 0 if buf.kind in ('shared', 'staging') else 2
            handle = self._new(buf.allocation, storage)
            self.mapping[buf.handle] = handle
            copies.append(copy_record(buf.handle, handle, buf.allocation))
        self._submit(copies, blit=True)
        self.rows = []
        for buf in self.buffers:
            before, clone, first, _ = self._compare(buf)
            require(first is None and before == clone, 'inconsistent compute replay snapshot')
            self.rows.append(dict(storage=buf.kind, bytes=buf.size, inputSha256=before))
        # Include the original pending upload copies in the first batch, even
        # though the guest's dirty ranges will be cleared at its completion.
        self.uploads = list(uploads)
        self.elapsed = time.monotonic() - started
        return True

    def finish(self, batches):
        started = time.monotonic()
        for batch in batches:
            rows = [substitute(r, self.mapping) for r in self.uploads]
            rows.extend(substitute(r, self.mapping) for r in batch)
            self._submit(rows)
            self.uploads = []
        changed = 0
        for buf, row in zip(self.buffers, self.rows, strict=True):
            original, repeated, first, last = self._compare(buf, output=row)
            row.update(originalSha256=original, replaySha256=repeated)
            if first is not None:
                row.update(firstDifference=first, lastDifference=last)
                changed += 1
        self.elapsed += time.monotonic() - started
        self.result.update(status='different' if changed else 'identical', differingBuffers=changed,
                           buffers=self.rows, allocationBytes=sum(b.allocation for b in self.buffers),
                           computeBatches=self.work, copyBatches=self.transfers,
                           diagnosticSeconds=round(self.elapsed, 6))
