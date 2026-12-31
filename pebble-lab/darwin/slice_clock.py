"""Synchronous ARM64 time slices on Windows x64 with Unicorn 2.1.4."""

from bisect import bisect_right
import ctypes as ct
import struct
from collections import Counter
from pathlib import Path

import unicorn as u
from unicorn.arm64_const import UC_ARM64_REG_PC as PC

from image import require
from host_tools import build_helper


class BlockSamples(ct.Structure):
    _fields_ = [('pcs', ct.POINTER(ct.c_uint64)), ('count', ct.c_uint32), ('capacity', ct.c_uint32),
                ('next', ct.c_int64), ('interval', ct.c_int64), ('dropped', ct.c_uint64),
                ('processors', ct.POINTER(ct.c_uint32))]


class BlockProfile:
    """Export offsets for executable images and aggregate hits in JIT ranges."""
    def __init__(self, image, capacity=524288, *, classes=None, jit=None):
        require(0 < capacity <= 524288, 'invalid profile capacity')
        images = getattr(image, 'images', [image])
        self.ranges = [(s.address, s.address+s.size, index, im.base)
                       for index, im in enumerate(images) for s in im.segments if s.prot & 4]
        self.storage = (ct.c_uint64 * capacity)()
        self.state = BlockSamples(self.storage, 0, capacity)
        self.classes = classes
        if classes is not None:
            self.processors = (ct.c_uint32 * capacity)()
            self.state.processors = self.processors
            self.class_totals = Counter()
        self.dropped = 0
        self.total = Counter()
        self.jit = jit
        self.classified = self.jit_count = self.jit_total = 0

    def before_jit_change(self):
        # A mapping can split, disappear or be reused before the next
        # checkpoint. Classify samples while the original spans are live.
        end = self.state.count
        if self.jit is None or end == self.classified:
            return
        ranges, mapped = self.jit
        if ranges:
            starts = sorted(ranges)
            for pc in self.storage[self.classified:end]:
                i = bisect_right(starts, pc)-1
                if i >= 0 and not pc % 4 and pc-starts[i] < mapped[starts[i]]:
                    self.jit_count += 1
        self.classified = end

    def snapshot(self, *, final=False):
        """Checkpoint rows are deltas. The final process row covers all checkpoints."""
        end = self.state.count
        entries = Counter()
        for pc in self.storage[:end]:
            key = next(((i, pc-base) for lo, hi, i, base in self.ranges
                        if lo <= pc < hi and pc >= base and not (pc-base) % 4), None)
            entries[key] += 1
        self.total.update(entries)
        cpu = {}
        if self.jit is not None:
            self.before_jit_change()
            self.jit_total += self.jit_count
            # Keep unmapped as the historical count outside Mach-O images.
            # Expose only a count for JIT mappings, never PCs or code bytes.
            cpu['jitSamples'] = self.jit_total if final else self.jit_count
            self.classified = self.jit_count = 0
        if self.classes is not None:
            counts = Counter(self.classes.get(key) for key in self.processors[:end])
            self.class_totals.update(counts)
            if final:
                counts = self.class_totals
            cpu['cpuSamples'] = dict(highest=counts[1], other=counts[0], unknown=counts[None])
        dropped = self.state.dropped - self.dropped
        self.dropped = self.state.dropped
        # The guest is stopped in the synchronous output service. All its
        # clocks share this buffer. Preserve the next timestamp and the
        # cumulative drop count, then reuse the slots for the next interval.
        self.state.count = 0
        if final:
            entries, dropped = self.total.copy(), self.dropped
            cpu['checkpointCapacity'] = self.state.capacity
        unmapped = entries.pop(None, 0)
        return dict(intervalMilliseconds=10, samples=entries.total()+unmapped, unmapped=unmapped, **cpu,
                    dropped=dropped, hotspots=[dict(image=i, offset=off, samples=n)
                    for (i, off), n in entries.most_common(32 if final else 16)])


class State(ct.Structure):
    _fields_ = [('stop', ct.c_void_p), ('deadline', ct.c_int64), ('stopped_at', ct.c_uint64),
                ('blocks', ct.c_uint32), ('status', ct.c_int), ('full_blocks', ct.c_uint64),
                ('samples', ct.POINTER(BlockSamples)), ('joined', ct.c_void_p),
                ('interrupts', ct.c_void_p), ('previous', ct.c_uint64),
                ('quiet', ct.c_uint32), ('compute_stop', ct.c_uint32), ('quiet_target', ct.c_uint32),
                ('prior_quota', ct.c_uint32), ('hint_quota', ct.POINTER(ct.c_uint32)),
                ('period', ct.c_uint32), ('probe_period', ct.c_uint32)]


def build(source=None):
    source = source or Path(__file__).resolve().with_suffix('.c')
    return build_helper(source)


def publish_bounds(uc, address, low, high):
    """Publish a private stack interval without changing guest permissions."""
    if address == 0x40000b000 and isinstance(uc, u.Uc):
        if not hasattr(uc, '_congeal_publish'):
            from unicorn.unicorn_py3.unicorn import uclib
            fn = getattr(uclib, 'congeal_publish_bounds_v1', None)
            if fn:
                fn.argtypes = [ct.c_void_p, ct.c_uint64, ct.c_uint64]
                fn.restype = ct.c_int
            uc._congeal_publish = fn
        if uc._congeal_publish and uc._congeal_publish(uc._uch, low, high):
            return
    uc.mem_write(address, struct.pack('<QQ', low, high))


def link_text(uc, segments):
    """Register immutable ranges on engines supporting tracked direct ARM64 edges."""
    from unicorn.unicorn_py3.unicorn import uclib
    register = getattr(uclib, 'congeal_link_text_v1', None)
    if not register:
        return 0
    register.argtypes = [ct.c_void_p, ct.c_uint64, ct.c_uint64]
    register.restype = ct.c_int
    return sum(register(uc._uch, address, size) for address, size in segments)


class SliceClock:
    def __init__(self, uc, *, inline=True, profile=None):
        require(u.__version__ == '2.1.4' and ct.sizeof(ct.c_void_p) == 8,
                'timed slices require Unicorn 2.1.4 on Windows x64')
        from unicorn.unicorn_py3.unicorn import uclib

        self.dll = ct.CDLL(str(build()))
        self.dll.arm_slice.argtypes = [ct.POINTER(State), ct.c_uint64]
        self.dll.arm_slice.restype = None
        self.state = State(ct.cast(uclib.uc_emu_stop, ct.c_void_p))
        self.profile = profile
        if profile is not None:
            self.state.samples = ct.pointer(profile.state)
        self.handle = ct.c_size_t()
        err = uclib.uc_hook_add(uc._uch, ct.byref(self.handle), u.UC_HOOK_BLOCK,
                                 ct.cast(self.dll.check_slice, ct.c_void_p), ct.byref(self.state), 1, 0)
        if err:
            raise u.UcError(err)
        # The native callback holds a pointer to state for the entire life of uc.
        uc._congeal_clock = self
        self.inline = False
        register = getattr(uclib, 'congeal_slice_v1', None)
        if inline and register:
            register.argtypes = [ct.c_void_p, ct.c_size_t, ct.c_void_p]
            register.restype = ct.c_int
            self.inline = bool(register(uc._uch, self.handle, ct.byref(self.state, State.blocks.offset)))

        self.hint_budget = 32
        self.quota = (ct.c_uint32 * 2)()
        self.state.hint_quota = self.quota
        self.hints = False
        register = getattr(uclib, 'congeal_yield_v1', None)
        if self.inline and register:
            register.argtypes = [ct.c_void_p, ct.c_size_t, ct.c_void_p]
            register.restype = ct.c_int
            self.hints = bool(register(uc._uch, self.handle, self.quota))

    @property
    def yields(self):
        return self.quota[1]

    @property
    def blocks(self):
        """Cumulative block hook visits. The current block may stop before execution."""
        state = self.state
        return state.full_blocks + (state.period - state.blocks if state.blocks else 0)

    def run(self, uc, pc, stop, us, *, hints=False):
        # Bound repeated spin hints only if a peer can make progress.
        self.quota[0] = self.hint_budget if self.hints and hints else 0
        self.dll.arm_slice(ct.byref(self.state), us)
        uc.emu_start(pc, stop, timeout=0, count=0)
        if self.state.status:
            raise u.UcError(self.state.status)
        if self.state.stopped_at:
            require(uc.reg_read(PC) == self.state.stopped_at, 'inconsistent ARM64 resume address')
