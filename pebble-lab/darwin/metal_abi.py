"""ObjC Metal texture and buffer calls from the ARM64 guest to ReverseMolten.

Guest objects store only descriptors and guest IDs. Native handles and data
pointers used by the C ABI always come from this process.
"""
import ctypes as ct
import hashlib
import operator
import posixpath
import struct
import time
from array import array
from collections.abc import Sequence
from contextlib import ExitStack
from functools import partial

import unicorn as u
from unicorn import UC_QUERY_PAGE_SIZE, UC_PROT_READ, UC_PROT_WRITE
from unicorn.arm64_const import UC_ARM64_REG_SP as SP
from guest_regions import intersecting
from image import require

P, U, Q, B = ct.c_void_p, ct.c_uint32, ct.c_uint64, ct.c_bool
Done = ct.CFUNCTYPE(None, P)
PIXEL_BYTES={fmt:size for size,values in (
    (1,(1,10,11,12,13,14)),
    (2,(20,22,23,24,25,30,31,32,33,34,250)),
    (4,(53,54,55,60,62,63,64,65,70,71,72,73,74,80,81,90,91,92,93,94,252)),
    (8,(103,104,105,110,112,113,114,115,260)),
    (16,(123,124,125))) for fmt in values}
BLOCK_BYTES={k:8 if k in (130,131,140,141) else 16 for k in
             (130,131,132,133,134,135,140,141,142,143,150,151,152,153)}
FORMATS=PIXEL_BYTES | BLOCK_BYTES
# X32_Stencil8 reads one byte per texel from the stencil aspect of D32S8.
VIEW_FORMATS = FORMATS | {261: 1}
OPTION_FIELDS = {'cpuCacheMode': (0, 15), 'storageMode': (4, 15), 'hazardTrackingMode': (8, 3)}
STORAGE_SOURCES = ('default', 'storageMode', 'resourceOptions')
TEX_2D = 'texture2DDescriptorWithPixelFormat:width:height:mipmapped:'
TEX_CUBE = 'textureCubeDescriptorWithPixelFormat:size:mipmapped:'
TEXTURE_DEFAULTS = dict(swizzle=0x05040302, pixelFormat=70, width=1, height=1, depth=1, mipmapLevelCount=1,
                        sampleCount=1, arrayLength=1, textureType=2, storageMode=0, usage=1,
                        cpuCacheMode=0, hazardTrackingMode=0, allowGPUOptimizedContents=1)
# Plain integer properties of an existing texture. No object-returning
# accessors, mutable descriptors, dynamic queries or resource ownership.
TEXTURE_QUERIES = ('pixelFormat', 'width', 'height', 'depth', 'textureType', 'mipmapLevelCount',
                   'arrayLength', 'sampleCount', 'usage', 'storageMode')
TEXTURE_SETTERS = {
    'setUsage:': ('usage', tuple(x for x in range(56) if not x & 8)),
    'setStorageMode:': ('storageMode', (0, 1, 2)),
    'setCpuCacheMode:': ('cpuCacheMode', (0, 1)),
    'setHazardTrackingMode:': ('hazardTrackingMode', (0, 1, 2)),
    'setSampleCount:': ('sampleCount', (1, 2, 4, 8, 16, 32, 64)), 'setDepth:': ('depth', range(1, 2049)),
    'setAllowGPUOptimizedContents:': ('allowGPUOptimizedContents', (0, 1)),
    'setTextureType:': ('textureType', tuple(range(10))),
    'setPixelFormat:': ('pixelFormat', FORMATS),
    'setMipmapLevelCount:': ('mipmapLevelCount', range(1, 16)),
    'setWidth:': ('width', range(1, 16385)), 'setHeight:': ('height', range(1, 16385)),
    'setArrayLength:': ('arrayLength', range(1, 2049)),
}


def resource_options(desc):
    return sum(desc.get(key, 0) << shift for key, (shift, _) in OPTION_FIELDS.items())


def linear_storage(requested, backing, inherit):
    """Keep strict storage matching unless a shared request can use a managed alias."""
    if requested == backing or (inherit and requested == 0 and backing == 1):
        return backing
    raise ValueError('incompatible linear texture storage')


def set_options(desc, options):
    # Metal packs CPU cache, storage and hazard tracking into independent
    # fields. Validate the whole value before changing the descriptor.
    require(not (options & ~0x331) and ((options >> 4) & 15) != 3 and (options >> 8) != 3,
            'unsupported texture resource options')
    for key, (shift, mask) in OPTION_FIELDS.items():
        value = (options >> shift) & mask
        if value or key == 'storageMode' or key in desc:
            desc[key] = value

def layout(fmt,w,h):
    # Region coordinates stay in pixels. Pitches and allocations count
    # whole compression blocks, including the tail of the mip chain.
    block=4 if fmt in BLOCK_BYTES else 1
    return ((w+block-1)//block)*VIEW_FORMATS[fmt],(h+block-1)//block,block

def bc_copy_extent(src, level, origin, dst, dst_level, dst_origin, w, h):
    """Turn a full padded final block into the common Vulkan mip edge."""
    fmt = src['pixelFormat']
    if fmt not in BLOCK_BYTES or dst['pixelFormat'] != fmt:
        return w, h

    def axis(size, key, pos):
        a = max(1, src[key] >> level) - origin[pos]
        b = max(1, dst[key] >> dst_level) - dst_origin[pos]
        require(origin[pos] % 4 == 0 and dst_origin[pos] % 4 == 0, 'unaligned BC blit origin')
        if a == b and a > 0 and size == (a+3)//4*4:
            return a
        require(size % 4 == 0 or a == b == size, 'unaligned BC blit extent')
        return size

    return axis(w, 'width', 0), axis(h, 'height', 1)


def blit_layout(desc, w, h, option):
    """Packed row, row count, block width and offset alignment for a buffer transfer."""
    fmt = desc['pixelFormat']
    if option:
        require((option == 1 and fmt in (252, 260)) or (option == 2 and fmt == 260),
                'invalid depth/stencil blit option')
        unit = 4 if option == 1 else 1
        return w * unit * desc.get('sampleCount', 1), h, 1, unit
    require(fmt != 260, 'combined depth/stencil blit requires an aspect')
    return (*layout(fmt, w, h), VIEW_FORMATS[fmt])


def transfer_bytes(row, rows, pitch, depth, image_pitch):
    plane = (rows-1)*pitch + row
    require(depth > 0 and (image_pitch >= plane or (depth == 1 and image_pitch == 0)),
            'invalid blit buffer layout')
    return (depth-1)*image_pitch + plane


def slices(desc):
    return desc.get('arrayLength',1)*(6 if desc.get('textureType') in (5,6) else 1)


def texture_size(desc, level=None):
    """Packed CPU bytes for one subresource or all subresources in a view."""
    if level is None:
        return slices(desc) * sum(texture_size(desc, i) for i in range(desc['mipmapLevelCount']))
    row, rows, _ = layout(desc['pixelFormat'], max(1, desc['width'] >> level),
                           max(1, desc['height'] >> level))
    return row * rows * desc.get('sampleCount', 1) * max(1, desc.get('depth', 1) >> level)


BLIT = 'MTLBlitCommandEncoder'
COPY_ALL = 'copyFromTexture:toTexture:'
COPY_RANGE = ('copyFromTexture:sourceSlice:sourceLevel:toTexture:destinationSlice:destinationLevel:'
              'sliceCount:levelCount:')
UPLOAD = ('copyFromBuffer:sourceOffset:sourceBytesPerRow:sourceBytesPerImage:'
          'sourceSize:toTexture:destinationSlice:destinationLevel:destinationOrigin:')
COPY_IMAGE = ('copyFromTexture:sourceSlice:sourceLevel:sourceOrigin:sourceSize:'
              'toTexture:destinationSlice:destinationLevel:destinationOrigin:')
DOWNLOAD = ('copyFromTexture:sourceSlice:sourceLevel:sourceOrigin:sourceSize:'
            'toBuffer:destinationOffset:destinationBytesPerRow:destinationBytesPerImage:')


@Done
def _completed(user):
    # Legacy libraries require a live callback. rm_wait/status verify completion.
    pass


def commit_for_wait(lib, cmd):
    # A Python callback on the runtime's completion thread would acquire the
    # GIL and create a thread state just to return. The guest's handlers run
    # on the launch thread after the explicit wait as before.
    commit = getattr(lib, 'rm_commit_unobserved', None)
    return commit(cmd) if commit is not None else lib.rm_commit(cmd, _completed, None)


def _plain_memory(uc):
    # Reserved VM, instrumentation and test doubles may override either
    # accessor. Never bypass their bounds checks or lazy page commitment.
    return (u.__version__ == '2.1.4' and isinstance(uc, u.Uc)
            and getattr(uc.mem_read, '__func__', None) is u.Uc.mem_read
            and getattr(uc.mem_write, '__func__', None) is u.Uc.mem_write)


def _upload_bytes(uc, source, dst, length):
    """Read checked guest addresses into an unpublished native buffer."""
    if length >= 4096 and _plain_memory(uc):
        from unicorn.unicorn_py3.unicorn import uclib
        for off in range(0, length, 1 << 20):
            n = min(1 << 20, length-off)
            target = ct.cast(dst+off, ct.POINTER(ct.c_char))
            status = uclib.uc_mem_read(uc._uch, source+off, target, n)
            if status:
                raise u.UcError(status, source+off, n)
        return
    for off in range(0, length, 256 << 10):
        n = min(256 << 10, length-off)
        ct.memmove(dst+off, bytes(uc.mem_read(source+off, n)), n)


def _copy_download(metal, lib, cmd, dst, n, row, pitch):
    """Use native handles only. Guest objects stay on the translated thread."""
    started = time.perf_counter_ns()
    metal.checked(lib.rm_wait(cmd, False))
    require(lib.rm_status(cmd) == 4, 'GPU download failed')
    raw = ct.string_at(metal.checked(lib.rm_contents(dst)), n)
    if pitch != row:
        raw = b''.join(raw[i:i+row] for i in range(0, n, pitch))
    return raw, time.perf_counter_ns() - started


class Record(ct.Structure):
    """include/ReverseMolten/API.hpp RMRecord, 64-bit host ABI."""
    _fields_ = [('op', U), ('slot', U), ('a', P), ('b', P), ('args', Q*12),
                ('floats', ct.c_double*6), ('data', P), ('length', ct.c_size_t)]


class DrawHistory(Sequence):
    """Diagnostic draws in order. Expand redundant metadata only when inspected."""

    def __init__(self, draws):
        self._parts = list(draws)
        self._count = len(draws)

    def append(self, draw):
        self._parts.append(draw)
        self._count += 1

    def indirect(self, template, offsets):
        # Both the native ring and the original dictionary can be reused.
        require(self._parts and self._parts[-1] is template and type(template) is dict
                and isinstance(offsets, memoryview) and offsets.ndim == 1
                and offsets.format == 'Q' and 0 < len(offsets) <= 65536 - self._count,
                'invalid diagnostic draw run')
        self._parts.append((template.copy(), memoryview(offsets.tobytes()).cast('Q')))
        self._count += len(offsets)

    def __len__(self):
        return self._count

    def __iter__(self):
        for part in self._parts:
            if type(part) is dict:
                yield part
            else:
                template, offsets = part
                for offset in offsets:
                    yield dict(template, indirectOffset=offset)

    def __getitem__(self, index):
        if isinstance(index, slice):
            return list(self)[index]
        index = operator.index(index)
        if index < 0:
            index += self._count
        if not 0 <= index < self._count:
            raise IndexError(index)
        if index == self._count - 1:
            part = self._parts[-1]
            return part if type(part) is dict else dict(part[0], indirectOffset=part[1][-1])
        for part in self._parts:
            if type(part) is dict:
                if not index:
                    return part
                index -= 1
            else:
                template, offsets = part
                if index < len(offsets):
                    return dict(template, indirectOffset=offsets[index])
                index -= len(offsets)
        raise IndexError(index)

    def __eq__(self, other):
        if not isinstance(other, (list, DrawHistory)):
            return NotImplemented
        return len(self) == len(other) and all(a == b for a, b in zip(self, other))


class _DenseDraws(Sequence):
    """One checked indirect draw and a count, expanding on mutable inspection."""
    __slots__ = ('head', 'count', '_block')

    def __init__(self, head, count, last):
        require(type(head) is Record and head.op in (45, 46) and not head.data and not head.length,
                'invalid indirect run head')
        field, step = (2, 20) if head.op == 46 else (0, 16)
        require(2 <= count <= 65536 and 0 <= last < 1 << 64
                and head.args[field] + (count-1)*step == last, 'invalid indirect run extent')
        self.head = Record.from_buffer_copy(head)
        self.count = count
        self._block = None

    def __len__(self):
        return self.count

    def representative(self):
        # State walkers and counters do not need the full array.
        return self._block[0] if self._block is not None else Record.from_buffer_copy(self.head)

    def materialize(self):
        if self._block is None:
            field, step = (2, 20) if self.head.op == 46 else (0, 16)
            first = self.head.args[field]
            offsets = range(first, first + step*self.count, step)
            self._block = _draw_block(self.head, memoryview(array('Q', offsets)))
        return self._block

    def __getitem__(self, index):
        return self.materialize()[index]

    def __iter__(self):
        return iter(self.materialize())


def _draw_block(source, offsets):
    count = len(offsets)
    block = (Record * count).from_buffer(bytearray(source) * count)
    stride = ct.sizeof(Record) // ct.sizeof(Q)
    field = Record.args.offset // ct.sizeof(Q) + (2 if source.op == 46 else 0)
    memoryview(block).cast('B').cast('Q')[field::stride] = offsets
    return block


class DrawCommands:
    """Ordered host records with contiguous runs of checked indirect draws.

    Only the native import gate creates a run. Guest data may supply checked
    offsets, never command bytes or host pointers. Indexing and iteration still
    expose all logical commands for diagnostics and indirect compute expansion.
    """
    def __init__(self, records):
        self._parts = list(records)
        require(all(type(r) is Record for r in self._parts), 'invalid command record')
        self.count = len(self._parts)

    def __len__(self):
        return self.count

    def __iter__(self):
        for item in self._parts:
            if type(item) is Record:
                yield item
            else:
                yield from item

    def __getitem__(self, index):
        if isinstance(index, slice):
            return list(self)[index]
        if index == -1:
            item = self._parts[-1]
            return item if type(item) is Record else item[-1]
        if index < 0:
            index += self.count
        if not 0 <= index < self.count:
            raise IndexError(index)
        for item in self._parts:
            if type(item) is Record:
                if not index:
                    return item
                index -= 1
            else:
                if index < len(item):
                    return item[index]
                index -= len(item)
        raise IndexError(index)

    def append(self, record):
        require(type(record) is Record, 'invalid command record')
        self._parts.append(record)
        self.count += 1

    def extend(self, records):
        for r in records:
            self.append(r)

    def indirect(self, source, offsets):
        count = len(offsets)
        require(type(source) is Record and source.op in (45, 46) and not source.data
                and not source.length and 0 < count <= 65536-self.count
                and isinstance(offsets, memoryview) and offsets.format == 'Q' and offsets.ndim == 1,
                'invalid indirect draw run')
        # The source is a scalar draw validated by the normal encoder.
        require(self._parts and self._parts[-1] is source, 'missing checked draw')
        self._parts.append(_draw_block(source, offsets))
        self.count += count

    def dense(self, source, count, last):
        """Called after the native gate has verified every intervening offset."""
        require(self._parts and self._parts[-1] is source and type(count) is int
                and count-1 <= 65536-self.count,
                'missing or oversized checked draw run')
        self._parts[-1] = _DenseDraws(source, count, last)
        self.count += count-1

    def groups(self):
        """Expose a representative and its count for state and statistics only."""
        for item in self._parts:
            if type(item) is Record:
                yield item, 1
            elif type(item) is _DenseDraws:
                yield item.representative(), len(item)
            else:
                yield item[0], len(item)


def state_records(records):
    """Keep every state change, transfer and dispatch, plus each run's first draw."""
    if type(records) is DrawCommands:
        return (item if type(item) is Record else item.representative()
                for item in records._parts if type(item) in (Record, _DenseDraws))
    return records


def pack_runs(records, uploads=()):
    """Pack an all-dense command list for rm_record_runs, or request ordinary replay."""
    if type(records) is not DrawCommands or len(records) + len(uploads) > 65536:
        return None
    require(all(type(r) is Record for r in uploads), 'invalid command upload')
    heads = list(uploads)
    lengths = [1]*len(uploads)
    saved = 0
    for item in records._parts:
        if type(item) is Record:
            heads.append(item)
            lengths.append(1)
        elif type(item) is _DenseDraws and item._block is None:
            heads.append(item.head)
            lengths.append(len(item))
            saved += len(item)-1
        else:
            # Keep nonuniform offsets and any diagnostic modifications intact.
            return None
    if not saved:
        return None
    require(len(heads)+saved == len(records)+len(uploads), 'invalid logical record count')
    raw = (Record * len(heads)).from_buffer(bytearray().join(heads))
    raw._records = heads
    return raw, (U * len(heads))(*lengths)


def pack_records(records, uploads=()):
    """Copy a batch of checked host commands into the synchronous C ABI."""
    count = len(records)+len(uploads)
    array = Record * count
    if type(records) is DrawCommands:
        parts = [r.materialize() if type(r) is _DenseDraws else r for r in records._parts]
        require(all(type(r) is Record for r in uploads)
                and all(type(r) is Record or (isinstance(r, ct.Array) and type(r)._type_ is Record and len(r))
                        for r in parts), 'invalid command block')
        if uploads:
            parts = [*uploads, *parts]
        raw = bytearray().join(parts)
        require(len(raw) == ct.sizeof(array), 'invalid command span')
        packed = array.from_buffer(raw)
        packed._records = records, uploads
        return packed
    if uploads:
        records = [*uploads, *records]
    if count < 16:
        return array(*records)
    # A Record exports the complete fixed-width ABI including any padding.
    # Copy the buffers in order, avoiding a ctypes field assignment per row.
    # Only host-created Records may supply bytes, never an arbitrary buffer.
    require(all(type(r) is Record for r in records), 'invalid command record')
    packed = array.from_buffer(bytearray().join(records))
    # Keep any ctypes-owned inline payloads alive through rm_record.
    packed._records = records
    return packed


def _worker_change(metal, ptr):
    """Invalidate one CPU view or heap placement on the parked parent."""
    metal.worker_epoch += 1
    edits = getattr(metal, '_worker_edits', None)
    if edits is not None:
        # Only a resident shared pool subscribes. Losing the journal is safe
        # and forces a full validation after a long gap between launches.
        if len(edits) < 4096:
            edits.append(ptr)
        else:
            metal._worker_edits = None


class MetalABI:
    _worker_edits = None
    # A monotonically increasing revision of exposed CPU views and all
    # resource placements. The first mutation creates an instance value.
    worker_epoch = 0

    def __init__(self, vm):
        self.vm = vm
        # Swift pendingAtlasUploads holds a strong MTLBuffer and a slice index.
        staged = 'So9MTLBuffer_p3buf_Si5slicet'
        vm.abi.layout[staged] = (16, 16, 0x10007, 0)
        vm.abi.ref_offsets[staged] = (0,)
        self.textures = {}
        self.texture_sizes = {}
        self.bc_textures = {}
        self.bc_padded_blits = 0
        self.buffer_textures = {}
        self.linear_created = 0
        self.inherit_linear_storage = False
        self.linear_storage_overrides = 0
        self.linear_override_sources = dict.fromkeys(STORAGE_SOURCES, 0)
        self.linear_written = 0
        self.linear_read = 0
        self.linear_syncs = 0
        self.last_linear = None
        self.texture_views_created = 0
        self.live_texture_views = 0
        self.peak_texture_views = 0
        # Views have a native handle but no additional backing allocation.
        # Keep the original combined cap unless a larger handle budget is chosen.
        self.texture_handle_limit = 1024
        self.heaps={}
        self.placements={}
        self.heap_bytes=0
        self.heap_peak = self.heap_creates = self.shared_heap_creates = 0
        self.reused_requirements = 0
        self.texture_bytes = 0
        self.managed_textures = 0
        self.managed_texture_bytes = 0
        self.managed_texture_peak = 0
        self.synchronized_textures = 0
        self.texture_downloaded_bytes = 0
        # Larger trusted applications may request a larger per-process
        # budget. Leave the normal probe and Pebble budgets unchanged.
        self.buffer_limit=256<<20
        self.texture_limit=256<<20
        self.heap_limit=512<<20
        self.max_buffer=128<<20
        self.buffers = {}
        self.buffer_bytes = 0
        self.buffer_peak = 0
        self.local_shared_bytes = self.local_shared_peak = 0
        self.local_restore_bytes = 0
        self.buffer_handle_limit = 2048
        self.peak_buffer_handles = 0
        self.managed_buffers = 0
        self.managed_bytes = 0
        self.managed_peak = 0
        self.uploaded_bytes = 0
        self.downloaded_bytes = 0
        self.synchronized_buffers = 0
        self.no_copy_buffers = 0
        self.shadow_buffers = set()
        self.shadow_count = self.shadow_upload = self.shadow_download = 0
        self.file_libraries = 0
        self.data_libraries = 0
        self.page_size = vm.uc.query(UC_QUERY_PAGE_SIZE)
        self.mapping_top = 0x600000000
        self.devices = {}
        self.lib = None
        self.command_times = None
        self.uploads = []
        self.blit_status = None
        self._readback = None
        self._transfer = None

    def _bind(self):
        if self.lib is not None:
            return
        require(ct.sizeof(Record) == 184, 'wrong ReverseMolten record ABI')
        lib = self.vm.metal.lib
        for name, result, args in (
            ('texture', P, [P, U, U, U, U, U, U]),
            ('texture_layers', P, [P, U, U, U, U, U, U, U]),
            ('texture_requirements',B,[P]+[U]*8+[ct.POINTER(Q)]),
            ('texture_typed',P,[P]+[U]*8),
            ('texture_view',P,[P]+[U]*6),
            ('buffer_requirements',B,[P,Q,Q,ct.POINTER(Q)]),
            ('private_heap',P,[P,Q]),
            ('heap_buffer',P,[P,Q,Q]),
            ('heap_texture',P,[P,Q]+[U]*7),
            ('region', B, [P, B, U, U, U, U, U, Q, P, Q]),
            ('region_slice', B, [P, B, U, U, U, U, U, Q, P, Q, U]),
            ('object', P, [P, U, U]),
            ('buffer', P, [P, Q, U, P]),
            ('contents', P, [P]),
            ('record', P, [P, ct.POINTER(Record), Q]),
            ('commit', B, [P, Done, P]),
            ('wait', B, [P, B]),
            ('status', U, [P]),
        ):
            fn = getattr(lib, 'rm_' + name)
            fn.restype = result
            fn.argtypes = args
        # Keep older lab builds usable without fabricating host timestamps.
        commit = getattr(lib, 'rm_commit_unobserved', None)
        if commit is not None:
            commit.restype, commit.argtypes = B, [P]
        self.record_profiled = getattr(lib, 'rm_record_profiled', None)
        if self.record_profiled is not None:
            self.record_profiled.restype = P
            self.record_profiled.argtypes = [*lib.rm_record.argtypes, ct.POINTER(Q)]
        self.record_runs = getattr(lib, 'rm_record_runs', None)
        if self.record_runs is not None:
            self.record_runs.restype = P
            self.record_runs.argtypes = [*lib.rm_record.argtypes, ct.POINTER(U), ct.POINTER(Q)]
        self.command_times = getattr(lib, 'rm_command_times', None)
        if self.command_times is not None:
            self.command_times.restype, self.command_times.argtypes = B, [P, ct.POINTER(Q)]
        for name, result, args in (
            ('buffer_device_local', B, [P]),
            ('device_unified_memory', B, [P]),
            ('texture_with_samples', P, [P]+[U]*9),
            ('texture_with_depth', P, [P]+[U]*10),
            ('texel_buffer_alignment', Q, [P, U]),
            ('buffer_texture_typed', P, [P, U, U, U, U, Q, Q, U]),
            ('region_volume', B, [P, B, U, U, U, U, U, Q, P, Q, U, U, U, Q]),
            ('texture_view_swizzle', P, [P]+[U]*7),
            ('texture_swizzle', P, [P]+[U]*11),
            ('texture_requirements_with_samples', B, [P]+[U]*9+[ct.POINTER(Q)]),
            ('heap_texture_with_samples', P, [P,Q]+[U]*8),
            ('heap_texture_with_depth', P, [P,Q]+[U]*9),
            ('texture_requirements_with_depth', B, [P]+[U]*10+[ct.POINTER(Q)]),
        ):
            fn = getattr(lib, 'rm_'+name, None)
            if fn is not None:
                fn.restype, fn.argtypes = result, args
        self.lib = lib

    def unified_profile(self, device):
        if getattr(self.vm.extension, 'experimental_family', 0) != 5001:
            return False
        if not hasattr(self, '_unified_caps'):
            self._unified_caps = {}
        if device not in self._unified_caps:
            self._unified_caps[device] = self.supports_family(device, 5001)
        return self._unified_caps[device]

    def supports_family(self, device, family):
        # Opt-in, partial shader-selection profile, not a conformance claim.
        profile = getattr(self.vm.extension, 'experimental_family', 0)
        if profile == 5001:
            # Metal 3 is an independent family. This compute-only probe must
            # not cause a positive response to Apple GPU family queries.
            if family != 5001:
                return False
            self.simd32_queries = getattr(self, 'simd32_queries', 0) + 1
            api = self.vm.metal.lib
            capable = getattr(api, 'rm_device_simd32_compute', None)
            limit = getattr(api, 'rm_device_compute_limit', None)
            if not capable or not limit:
                return False
            capable.argtypes, capable.restype = [P], B
            limit.argtypes, limit.restype = [P, U], U
            limits = (1024, 1024, 1, 32768, 1024)
            if not capable(device) or any(limit(device, i) < n for i, n in enumerate(limits)):
                return False
            self.simd32_accepted = getattr(self, 'simd32_accepted', 0) + 1
            return True
        if profile == 2002:
            if family not in (2001, 2002):
                return False
        elif profile == 7:
            # Experimental Apple 7 shader selection for ARM-only graphics apps.
            # Require the Mac graphics checks, BC textures and a compute subgroup
            # of 32 in addition to the Apple 4 sample and workgroup limits.
            if not 1001 <= family <= 1007 or not self.supports_bc(device):
                return False
            capable = getattr(self.vm.metal.lib, 'rm_device_simd32_compute', None)
            if not capable:
                return False
            capable.argtypes, capable.restype = [P], B
            if not capable(device):
                return False
        elif profile not in (1, 4) or not 1001 <= family <= 1000 + profile:
            return False
        api = self.vm.metal.lib
        query = getattr(api, 'rm_device_compute_limit', None)
        if not query or not hasattr(api, 'rm_supports_texture_sample_count'):
            return False
        query.argtypes, query.restype = [P, U], U
        limits = (512, 512, 1, 16384, 512)
        if profile in (4, 7, 2002):
            name = 'rm_device_mac_graphics' if profile in (7, 2002) else 'rm_device_cube_and_quad'
            capability = getattr(api, name, None)
            if not capability:
                return False
            capability.argtypes, capability.restype = [P], B
            if not capability(device):
                return False
            limits = (1024, 1024, 1, 32768, 1024)
        return (all(query(device, i) >= n for i, n in enumerate(limits))
                and self.supports_samples(device, 1) and self.supports_samples(device, 4))

    def supports_bc(self, device):
        query = getattr(self.vm.metal.lib, 'rm_device_bc_textures', None)
        if not query:
            return False
        query.restype, query.argtypes = B, [P]
        return bool(query(device))

    def supports_samples(self, device, count):
        if count not in (1, 2, 4, 8, 16, 32, 64):
            return False
        api = self.vm.metal.lib
        query = getattr(api, 'rm_supports_texture_sample_count', None)
        if not query or not hasattr(api, 'rm_texture_with_samples'):
            return count == 1
        query.restype, query.argtypes = B, [P,U]
        return bool(query(device, count))

    def _linear_api(self):
        # Older private lab builds can still use the non-linear subset.
        self._bind()
        for name, result, args in (
            ('linear_texture_alignment', Q, [P, U]),
            ('buffer_texture', P, [P, U, U, U, U, Q, Q]),
        ):
            fn = getattr(self.lib, 'rm_' + name, None)
            if fn is None:
                raise NotImplementedError('rebuild the Metal backend for buffer-backed textures')
            fn.restype, fn.argtypes = result, args

    def close(self):
        if self._transfer is not None:
            self.finish_download()
        self._release_readback()
        # During final VM teardown the guest has already destroyed parts
        # of its object graph. Drain native ownership in dependency order.
        # Replaying guest ARC on dangling labels or device edges here can
        # interrupt the drain and leave live Vulkan resources behind.
        if getattr(self.vm, 'closing', False):
            while self.textures:
                _, handle = self.textures.popitem()  # newest views first
                self.vm.metal.destroy(handle)
            self.texture_sizes.clear()
            self.buffer_textures.clear()
            self.texture_bytes = self.managed_texture_bytes = self.live_texture_views = 0
            for ptr in tuple(self.buffers):
                self._drop_buffer_storage(ptr)
            while self.heaps:
                _, handle = self.heaps.popitem()
                self.vm.metal.destroy(handle)
            self.heap_bytes = 0
            self.placements.clear()
            self.devices.clear()
            return
        # Release views before their parent textures, including nested views.
        for ptr in reversed(tuple(self.textures)):
            self.release_texture(ptr)
        for ptr in tuple(self.buffers):
            self.release_buffer(ptr)
        for ptr in tuple(self.heaps):
            self.release_heap(ptr)
        self.devices.clear()

    def _forget_storage(self, ptr):
        resource = getattr(self.vm, 'native_resource_type', None)
        if resource is not None:
            obj = self.vm.objects.get(ptr)
            if type(obj) is resource and obj.slot is not None:
                obj.slot.storage_info = 0
                obj.slot.device = obj.slot.length = obj.slot.binding_epoch = 0
                if obj.kind == 'MTLBuffer':
                    obj.slot.guest_address = obj.slot.guest_length = 0
                elif obj.kind == 'MTLTexture':
                    obj.slot.texture_buffer = obj.slot.texture_parent = 0

    def release_heap(self,ptr):
        if ptr in self.heaps:
            self._forget_storage(ptr)
            self.vm.metal.destroy(self.heaps.pop(ptr))
            self.heap_bytes-=self.vm.handle(ptr,'MTLHeap')['size']
            self.vm.ref(self.devices.pop(ptr),-1)

    def _unplace(self,ptr):
        heap=self.placements.pop(ptr,0)
        if heap:
            _worker_change(self, ptr)
            self.vm.handle(heap,'MTLHeap')['ranges'].pop(ptr)
            self.vm.ref(heap,-1)

    def _place(self,heap,desc,op,args,*,reserved=0):
        vm=self.vm
        dev=desc['device']
        texture=op.startswith('newTexture')
        placement=op.endswith('offset:')
        require(desc['type']==int(placement),'wrong heap allocation mode')
        shared = desc['storageMode'] == 0
        if texture:
            out=(Q*2)()
            texture_desc = vm.handle(args[0], 'MTLTextureDescriptor')
            require(texture_desc.get('storageMode', 0) == desc['storageMode'], 'heap texture storage mismatch')
            self._texture(dev,args[0],out)
        else:
            require(args[1] & ~0x331 == 0 and args[1] >> 8 <= 2 and
                    (args[1] >> 4) & 15 == desc['storageMode'] and
                    args[1] & 15 == desc['cpuCacheMode'], 'heap buffer options')
            native = vm.handle(dev, 'MTLDevice')
            gate = getattr(vm, 'native_gate', None)
            out = gate.placement_requirements(dev, *args[:2]) if gate and type(self) is MetalABI else None
            if out is not None:
                self.reused_requirements += 1
            else:
                out = (Q*2)()
                vm.metal.checked(self.lib.rm_buffer_requirements(native, *args[:2], out))
        size,align=out
        require(size>0 and align and not align&(align-1),'invalid heap requirements')
        if shared and not texture:
            # Guest CPU mappings are page-granular. Round the reservation,
            # leaving the buffer's reported length and GPU bounds unchanged.
            align = max(align, self.page_size)
            size = (size + self.page_size - 1) & -self.page_size
        if placement:
            off=args[1 if texture else 2]
        else:
            off=0
            for start,end in sorted(desc['ranges'].values()):
                if off+size<=start:break
                off=max(off,(end+align-1)&-align)
        require(off%align==0,'unaligned heap offset')
        if off+size>desc['size']:return 0
        loc=(self.heaps[heap],off)
        ptr=(self._texture(dev,args[0],placement=loc) if texture else
             self._buffer(dev,*args[:2],placement=loc,reserved=reserved))
        vm.objects[ptr][1].update(heap=heap,heapOffset=off,allocatedSize=size)
        desc['ranges'][ptr]=(off,off+size)
        self.placements[ptr]=vm.ref(heap,1)
        if not texture and type(self) is MetalABI and (gate := getattr(vm, 'native_gate', None)):
            gate.publish_storage(ptr, heap)
            if placement and not reserved and not gate.placement_selector:
                gate.capture_placement(heap)
        _worker_change(self, ptr)
        return ptr

    def _buffer(self, device, length, options, source=0, placement=None, *, reserved=0):
        """Use device-local backing and separate staging for managed buffers."""
        # Hazard tracking is independent of storage and CPU cache policy.
        # Untracked buffers still benefit from conservative Vulkan barriers.
        storage, hazard = (options >> 4) & 15, options >> 8
        if options & ~0x331 or hazard > 2 or storage > 2 or (source and storage == 2):
            return NotImplemented
        require(0 < length <= self.max_buffer, 'invalid Metal buffer length')
        # A guest mapping must never expose bytes belonging to a neighbouring
        # allocation. Reserve the complete last page, even for a 48-byte quad.
        size = (length + self.page_size - 1) & -self.page_size
        require(self.buffer_bytes + size <= self.buffer_limit, 'Metal buffer byte limit')
        require(len(self.buffers) < self.buffer_handle_limit, 'Metal buffer handle limit')
        vm = self.vm
        native = vm.handle(device, 'MTLDevice')
        self._bind()
        # The GPU side of a managed buffer lives in local device memory.
        # In particular, byte-wide read/modify/write in a kernel must not
        # translate into a stream of PCIe atomics on the CPU-visible copy.
        native_storage = 2 if storage == 1 else storage
        handle = vm.metal.checked(self.lib.rm_heap_buffer(*placement,length) if placement else
                                  self.lib.rm_buffer(native, size, native_storage, None))
        staging = None
        try:
            if storage == 1:
                staging = vm.metal.checked(self.lib.rm_buffer(native, size, 0, None))
            if source:
                # Copy in bounded chunks. The source is always a guest VA.
                dst = vm.metal.checked(self.lib.rm_contents(staging or handle))
                _upload_bytes(vm.uc, source, dst, length)
            info = dict(length=length, storageMode=storage, resourceOptions=options,
                        cpuCacheMode=options & 15, hazardTrackingMode=hazard, device=device)
            if reserved:
                # The worker only advanced the arena cursor. Materialize
                # the same 32-byte identity that Darwin.obj would allocate.
                arena = vm.native_gate.arena.state
                require(placement and not source and not reserved & 15 and
                        arena.base <= reserved <= arena.top - 32 and
                        reserved not in vm.objects and reserved not in vm.sizes,
                        'bad worker buffer reservation')
                ptr = reserved
                vm.sizes[ptr] = 32
                vm.objects[ptr] = vm.native_gate.object(ptr, 'MTLBuffer', info)
            else:
                ptr = vm.obj('MTLBuffer', info)
            self.devices[ptr] = vm.ref(device, 1)
            entry = dict(handle=handle, size=size, address=0)
            if staging:
                entry.update(staging=staging, dirty=[(0, length)] if source else [])
                self.managed_bytes += size
                self.managed_peak = max(self.managed_peak, self.managed_bytes)
            # Track the bound memory type, including reuse and OOM fallback.
            local = getattr(self.lib, 'rm_buffer_device_local', None)
            if storage == 0 and local is not None:
                if local(handle):
                    entry['localSharedDevice'] = native
                    self.local_shared_bytes += size
                    self.local_shared_peak = max(self.local_shared_peak, self.local_shared_bytes)
                else:
                    # The class is immutable for the lifetime of this backing.
                    entry['_host_visible_storage'] = handle
            self.buffers[ptr] = entry
            self.buffer_bytes += size
            self.buffer_peak = max(self.buffer_peak, self.buffer_bytes)
            self.peak_buffer_handles = max(self.peak_buffer_handles, len(self.buffers))
            self.managed_buffers += storage == 1
            if not placement and type(self) is MetalABI and (gate := getattr(vm, 'native_gate', None)):
                gate.publish_storage(ptr)
            vm.trace.append('Metal buffer %d bytes, storage %d' % (length, storage))
            return ptr
        except BaseException:
            if staging:
                vm.metal.destroy(staging)
            vm.metal.destroy(handle)
            raise

    @staticmethod
    def _modify(entry, start, length):
        """Preserve disjoint writes. A gap can contain newer GPU data."""
        if 'dirty' not in entry or not length:
            return
        MetalABI._modify_ranges(entry, [(start, start + length)])

    @staticmethod
    def _modify_ranges(entry, edits):
        ranges = []
        for lo, hi in sorted([*entry['dirty'], *edits]):
            if ranges and lo <= ranges[-1][1]:
                ranges[-1] = ranges[-1][0], max(hi, ranges[-1][1])
            else:
                ranges.append((lo, hi))
        require(len(ranges) <= 32768, 'too many distinct modified ranges')
        entry['dirty'] = ranges

    def pending_uploads(self, resources):
        # Inspect at commit, since the CPU may write after encoding.
        copies, pending = [], []
        linear = getattr(self, 'buffer_textures', {})
        if linear:
            resources = dict.fromkeys(linear.get(ptr, ptr) for ptr in resources)
        for ptr in resources:
            entry = self.buffers.get(ptr)
            if not entry or not entry.get('dirty'):
                continue
            for lo, hi in entry['dirty']:
                copy = Record(op=5, a=entry['staging'], b=entry['handle'])
                copy.args[:3] = lo, lo, hi - lo
                copies.append(copy)
            pending.append(entry)
        require(len(copies) <= 65534, 'too many managed copies')
        return ([Record(op=1), *copies, Record(op=4)] if copies else []), pending

    def _file_library(self, device, op, args):
        vm, system = self.vm, self.vm.extension
        if not getattr(system, 'process_files', False) and not getattr(system, 'readonly', None):
            return NotImplemented
        error = 0 if op == 'newDefaultLibrary' else args[1]
        if op in ('newDefaultLibrary', 'newDefaultLibraryWithBundle:error:'):
            root = system.bundle and system.bundle + '/Contents/Resources'
            if op != 'newDefaultLibrary' and (not args[0] or args[0] != vm.kit.bundle):
                info = vm.handle(args[0], 'NSBundle') if args[0] else None
                root = info.get('resourceRoot') if isinstance(info, dict) else None
            path = root and root + '/default.metallib'
        else:
            path = vm.handle(args[0], 'NSURL' if 'WithURL' in op else 'NSString') if args[0] else ''
            if len(path) > 4096 or any(c in path for c in '\0\\:'):
                path = None
            elif path:
                path = posixpath.normpath(posixpath.join(system.cwd, path))
        file = system.readonly.get(path)
        raw = None
        if file:
            require(file.resolve(strict=True) == file and file.is_file(), 'guest library changed')
            size = file.stat().st_size
            raw = b''
            if 24 <= size <= 32 << 20:
                with file.open('rb') as src:
                    raw = src.read(size + 1)
                require(len(raw) == size, 'guest library size changed')
        return self._binary_library(device, raw, error, from_file=True)

    def _binary_library(self, device, raw, error, *, from_file):
        vm = self.vm
        if raw and 24 <= len(raw) <= 32 << 20 and raw.startswith(b'MTLB'):
            handle = vm.metal.library(vm.handle(device, 'MTLDevice'), raw, len(raw), 0)
            if handle:
                if from_file:
                    self.file_libraries += 1
                else:
                    self.data_libraries += 1
                if error:
                    vm.abi.put(error, 'Q', 0)
                ptr = vm.obj('MTLLibrary', handle)
                vm.pipeline.remember_library(ptr, raw)
                if getattr(vm, 'trace_launches', False):
                    vm.library_records[ptr] = dict(sha256=hashlib.sha256(raw).hexdigest(), binary=True)
                return ptr
        if error:
            missing = from_file and raw is None
            failure = vm.obj('NSError', dict(domain='MTLLibraryErrorDomain', code=6 if missing else 1,
                             reason='Library file unavailable' if missing else 'Invalid library data'), True)
            vm.abi.put(error, 'Q', failure)
        return 0

    def _restore_local(self, entry, device, addr, size):
        """One synchronous staging allocation per released mapping."""
        from unicorn.unicorn_py3.unicorn import uclib
        vm, lib = self.vm, self.lib
        capacity = 16 << 20
        with ExitStack() as cleanup:
            queue = vm.metal.checked(lib.rm_object(device, 1, 64))
            cleanup.callback(vm.metal.destroy, queue)
            dst = vm.metal.checked(lib.rm_buffer(device, capacity, 0, None))
            cleanup.callback(vm.metal.destroy, dst)
            rows = (Record * 3)()
            rows[0].op, rows[2].op = 1, 4
            rows[1].op, rows[1].a, rows[1].b = 5, entry['handle'], dst
            for off in range(0, size, capacity):
                n = min(capacity, size-off)
                rows[1].args[:3] = (off, 0, n)
                cmd = vm.metal.checked(lib.rm_record(queue, rows, len(rows)))
                try:
                    vm.metal.checked(commit_for_wait(lib, cmd))
                    vm.metal.checked(lib.rm_wait(cmd, False))
                    require(lib.rm_status(cmd) == 4, 'GPU download failed')
                    # Only the destination returned by this device is a host
                    # pointer. Unicorn still translates the complete guest VA.
                    src = vm.metal.checked(lib.rm_contents(dst))
                    data = ct.cast(src, ct.POINTER(ct.c_char))
                    status = uclib.uc_mem_write(vm.uc._uch, addr+off, data, n)
                    if status:
                        raise u.UcError(status, addr+off, n)
                    self.local_restore_bytes += n
                finally:
                    vm.metal.destroy(cmd)

    def _restore_pages(self, entry):
        vm = self.vm
        addr, size = entry['address'], entry['size']
        # Metal releases the backing, but the app still owns its VM range.
        vm.uc.mem_map(addr, size, entry.get('guestProtection', UC_PROT_READ | UC_PROT_WRITE))
        # CPU reads from a write-combined BAR mapping can take seconds per
        # hundred MiB. Copy back through bounded cached blocks. Preserve even
        # a read-only mapping's final bytes because GPU writes are possible.
        device = entry.get('localSharedDevice')
        unified = getattr(self.lib, 'rm_device_unified_memory', None)
        if device and size > 16 << 20 and self._transfer is None and unified and not unified(device):
            if _plain_memory(vm.uc):
                return self._restore_local(entry, device, addr, size)
            saved_status = self.blit_status
            try:
                for offset in range(0, size, 16 << 20):
                    n = min(size - offset, 16 << 20)

                    def encode(r, dst):
                        r.op, r.a, r.b = 5, entry['handle'], dst
                        r.args[:3] = (offset, 0, n)

                    raw = self._download(device, n, encode)
                    vm.uc.mem_write(addr + offset, raw)
                    self.local_restore_bytes += n
            finally:
                self.blit_status = saved_status
            return
        native = vm.metal.checked(self.lib.rm_contents(entry.get('staging') or entry['handle']))
        for offset in range(0, size, 1 << 20):
            n = min(size - offset, 1 << 20)
            vm.uc.mem_write(addr + offset, ct.string_at(native + offset, n))

    def sync_shadows(self, active, upload):
        """Mirror unaligned shared subranges at synchronous command boundaries."""
        if not self.shadow_buffers:
            return
        for ptr in self.shadow_buffers.intersection(active):
            entry = self.buffers[ptr]
            addr, size = entry['address'], entry['borrowedLength']
            native = self.vm.metal.checked(self.lib.rm_contents(entry['handle']))
            for offset in range(0, size, 256 << 10):
                n = min(256 << 10, size-offset)
                if upload:
                    ct.memmove(native+offset, bytes(self.vm.uc.mem_read(addr+offset, n)), n)
                else:
                    self.vm.uc.mem_write(addr+offset, ct.string_at(native+offset, n))
            if upload:
                self.shadow_upload += size
            else:
                self.shadow_download += size

    def _borrow(self, device, addr, size, options, deallocator):
        """Keep guest pointer identity while the Vulkan buffer is live.

        One migration into CPU-visible GPU memory on bind, one back on
        release. No per-dispatch copying or user-supplied native pointer.
        """
        vm, system = self.vm, self.vm.extension
        if options & ~0x311 or options >> 8 > 2 or not hasattr(system, 'borrowed'):
            return NotImplemented
        if not addr or not size or addr % 16:
            return 0
        requested = size
        shadow = bool(addr % self.page_size)
        if not shadow:
            size = (size + self.page_size - 1) & -self.page_size
        # A page-aligned weight tensor may start inside a read-only private
        # mapping. Never extend the borrowed region beyond that one mapping
        # or increase its guest permissions, even while attached to Vulkan.
        end = addr + size
        mapped = any(p <= addr and end <= p+n and p not in system.jit_ranges for p, n in system.mapped.items())
        if not mapped and size > system.live.get(addr, 0):
            return 0
        if any(p < end and addr < p+n for p, n in system.borrowed.items()):
            return 0
        protection, cursor = None, addr
        for low, high, prot in intersecting(vm.uc, addr, end):
            if low <= cursor <= high:
                if prot not in (UC_PROT_READ, UC_PROT_READ | UC_PROT_WRITE):
                    return 0
                if protection is not None and prot != protection:
                    return 0
                protection, cursor = prot, high + 1
                if cursor >= end:
                    break
        if cursor < end or (not mapped and protection == UC_PROT_READ):
            return 0
        if shadow:
            # No page can be remapped without exposing adjacent guest bytes.
            # Only support disjoint, writable, private mapped subranges of
            # shared buffers. Keep the original address for contents and ARC.
            if not mapped or options & 0x30 or protection != UC_PROT_READ | UC_PROT_WRITE:
                return 0
            ptr = self._buffer(device, requested, options, source=addr)
            entry = self.buffers[ptr]
            _worker_change(self, ptr)
            entry.update(address=addr, borrowedLength=requested, borrowed=True, shadow=True)
            system.borrowed[addr] = requested
            self.shadow_buffers.add(ptr)
            self.shadow_count += 1
            return self._finish_borrow(ptr, entry, deallocator)
        # Move the entire final page, even for a short transfer. The public
        # length and deallocator still refer to the exact original byte count.
        ptr = self._buffer(device, size, options, source=addr)
        vm.handle(ptr, 'MTLBuffer')['length'] = requested
        entry = self.buffers[ptr]
        entry['borrowedLength'] = requested
        require(entry['size'] == size, 'unaligned borrowed buffer')
        native = vm.metal.checked(self.lib.rm_contents(entry.get('staging') or entry['handle']))
        _worker_change(self, ptr)
        entry['address'] = addr
        entry['guestProtection'] = protection
        vm.uc.mem_unmap(addr, size)
        try:
            vm.uc.mem_map_ptr(addr, size, protection, native)
        except BaseException:
            self._restore_pages(entry)
            entry['address'] = 0
            vm.ref(ptr, -1)
            raise
        system.borrowed[addr] = size
        entry['borrowed'] = True
        self.no_copy_buffers += 1
        return self._finish_borrow(ptr, entry, deallocator)

    def _finish_borrow(self, ptr, entry, deallocator):
        vm = self.vm
        if deallocator:
            block, result = vm.callbacks.copy_block(deallocator)
            entry['deallocator'] = block
            if result is None:
                # The block's guest copy helper must complete before returning
                # the buffer. lab_copy_done restores the requested result.
                lr, _ = vm.callbacks.continuations[-1]
                vm.callbacks.continuations[-1] = (lr, ptr)
                return None
        return ptr

    def _contents(self, buffer):
        vm = self.vm
        if vm.handle(buffer, 'MTLBuffer')['storageMode'] == 2:
            return 0
        entry = self.buffers[buffer]
        if not entry['address']:
            # Map the host-visible Vulkan allocation directly and lazily.
            # Non-executable virtual addresses have a guard page between them.
            address = self.mapping_top
            end = address + entry['size'] + self.page_size
            require(end < 0x10000000000, 'guest Metal address range exhausted')
            storage = entry.get('staging') or entry['handle']
            native = vm.metal.checked(self.lib.rm_contents(storage))
            vm.uc.mem_map_ptr(address, entry['size'], UC_PROT_READ | UC_PROT_WRITE, native)
            _worker_change(self, buffer)
            entry['address'] = address
            # Remember the identity of this cached, host-visible allocation.
            # Before sharing heap views the scheduler must also check every
            # placement, including textures and buffers without a CPU view.
            location = getattr(self.lib, 'rm_buffer_device_local', None)
            if (not entry.get('borrowed') and location and not entry.get('localSharedDevice')
                    and (entry.get('_host_visible_storage') == storage or not location(storage))):
                entry['_worker_mapping'] = (address, entry['size'], native)
                entry['_worker_storage'] = (entry['handle'], entry.get('staging'))
                if buffer in self.placements:
                    heap = self.placements[buffer]
                    desc = vm.handle(heap, 'MTLHeap')
                    entry['_worker_heap'] = (heap, self.heaps[heap], desc['ranges'][buffer])
            self.mapping_top = end
        return entry['address']

    def release_buffer(self, ptr):
        if ptr not in self.buffers:
            return
        self._drop_buffer_storage(ptr)
        self._unplace(ptr)
        self.vm.ref(self.devices.pop(ptr), -1)

    def _drop_buffer_storage(self, ptr):
        entry = self.buffers[ptr]
        self._forget_storage(ptr)
        if entry.get('address'):
            _worker_change(self, ptr)
        if entry.get('shadow'):
            self.shadow_buffers.remove(ptr)
        elif entry['address']:
            self.vm.uc.mem_unmap(entry['address'], entry['size'])
        if entry.get('borrowed'):
            del self.vm.extension.borrowed[entry['address']]
            if not getattr(self.vm, 'closing', False):
                if not entry.get('shadow'):
                    self._restore_pages(entry)
                if entry.get('deallocator'):
                    self.vm.callbacks.deallocators.append(
                        (entry['deallocator'], entry['address'], entry.get('borrowedLength', entry['size'])))
        if 'staging' in entry:
            self.vm.metal.destroy(entry['staging'])
            self.managed_bytes -= entry['size']
        self.vm.metal.destroy(entry['handle'])
        if entry.get('localSharedDevice'):
            self.local_shared_bytes -= entry['size']
        self.buffer_bytes -= entry['size']
        del self.buffers[ptr]

    def destroy_staged(self, array):
        """Release the references owned by a dying pendingAtlasUploads array.

        The command buffer has independent holds until submission completes.
        A Swift move into larger storage leaves the old array's count at zero.
        """
        vm = self.vm
        count = vm.abi.get(array+16)
        require(32+16*count <= vm.sizes[array], 'invalid staged atlas storage')
        for i in range(count):
            ptr = vm.abi.get(array+32+i*16)
            vm.handle(ptr, 'MTLBuffer')
            vm.ref(ptr, -1)

    def _texture(self, device, descriptor, requirements=None, placement=None, linear=None):
        vm = self.vm
        desc = vm.handle(descriptor, 'MTLTextureDescriptor').copy()
        source = desc.pop('_storageSource', 0)
        native = vm.handle(device, 'MTLDevice')
        self._bind()
        w, h = desc['width'], desc['height']
        layers = desc.get('arrayLength', 1)
        kind=desc.get('textureType',2)
        samples = desc.get('sampleCount', 1)
        depth = desc.get('depth', 1)
        swizzle = desc.get('swizzle', 0x05040302)
        if swizzle != 0x05040302:
            require(not linear and not placement and requirements is None and
                    hasattr(self.lib, 'rm_texture_swizzle'), 'unsupported swizzled texture backing')
        require(desc.get('allowGPUOptimizedContents', 1) or linear or kind == 9,
                'unoptimized textures must be buffer-backed')
        if kind == 7:
            require(not linear and layers == 1
                    and 1 <= depth <= 2048 and max(w, h) <= 2048, 'unsupported volume texture')
            require(hasattr(self.lib, 'rm_texture_with_depth'), 'volume textures require a newer backend')
        else:
            require(depth == 1, 'non-volume texture requires depth one')
        require((kind in (4, 8)) == (samples > 1), 'invalid multisample texture type')
        if samples > 1:
            require(not linear and desc['storageMode'] == 2 and desc['mipmapLevelCount'] == 1
                    and desc.get('depth', 1) == 1 and desc['pixelFormat'] not in BLOCK_BYTES,
                    'multisample textures require private storage and one uncompressed mip')
            require(self.supports_samples(native, samples), 'unsupported texture sample count')
        if linear:
            self._linear_api()
            buf, offset, pitch = linear
            src = vm.handle(buf, 'MTLBuffer')
            self.last_linear = dict(width=w, height=h, pixelFormat=desc['pixelFormat'],
                                    storageMode=desc['storageMode'], usage=desc['usage'],
                                    pitch=pitch, bufferMode=src['storageMode'], storageSource=source)
            require(buf in self.buffers and src['device'] == device, 'incompatible linear texture device')
            # Adapt only this private descriptor copy. The original descriptor
            # remains reusable, and the view keeps the buffer's sync semantics.
            requested = desc['storageMode']
            desc['storageMode'] = linear_storage(requested, src['storageMode'], self.inherit_linear_storage)
            require((kind == 2 or (kind == 9 and h == 1)) and layers == desc['mipmapLevelCount'] == 1 and
                    desc.get('depth', 1) == desc.get('sampleCount', 1) == 1 and
                    desc['pixelFormat'] in PIXEL_BYTES and desc['pixelFormat'] not in (250, 252, 260),
                    'unsupported linear texture descriptor')
            bpp = PIXEL_BYTES[desc['pixelFormat']]
            require(0 <= offset and offset % bpp == pitch % bpp == 0 and
                    w*bpp <= pitch <= 0xffffffff and offset + pitch*(h-1) + w*bpp <= src['length'],
                    'invalid linear texture layout')
            desc.update(buffer=buf, bufferOffset=offset, bufferBytesPerRow=pitch)
        require(1<=slices(desc)<=2048 and (kind in (1,3,6,8) or layers==1),'invalid layer count')
        if kind in (0, 1):
            require(h == 1 and depth == 1 and desc['mipmapLevelCount'] == 1, 'invalid 1D texture')
        require(kind not in (5,6) or w==h,'cube faces must be square')
        # Linear views have already been bounded by the complete pitched span
        # in their parent buffer. Permit a 512 MiB R32 shadow atlas while
        # keeping both the normal image limit and the cumulative byte budget.
        max_pixels = 1 << (27 if linear else 26)
        require(1 <= w <= (max_pixels if kind == 9 else 16384) and 1 <= h <= 16384
                and w*h <= max_pixels, 'invalid texture size')
        require(desc['pixelFormat'] in FORMATS, 'unsupported texture format')
        require(1<=desc['mipmapLevelCount']<=max(w,h,depth).bit_length(),'invalid mipmap count')
        managed = not linear and desc['storageMode'] == 1
        if managed:
            require(desc['pixelFormat'] not in (250, 252, 260), 'unsupported managed depth or stencil')
        size = texture_size(desc)
        args = (native, desc['pixelFormat'], w, h, desc['usage'], desc['storageMode'],
                desc['mipmapLevelCount'])
        if requirements is not None:
            if kind == 7:
                require(hasattr(self.lib, 'rm_texture_requirements_with_depth'),
                        'volume heap sizing requires a newer backend')
                return vm.metal.checked(self.lib.rm_texture_requirements_with_depth(
                    *args, layers, kind, samples, depth, requirements))
            if samples > 1:
                return vm.metal.checked(self.lib.rm_texture_requirements_with_samples(
                    *args, layers, kind, samples, requirements))
            return vm.metal.checked(self.lib.rm_texture_requirements(*args,layers,kind,requirements))
        require(len(self.textures) < self.texture_handle_limit, 'lab texture handle limit')
        require(len(self.textures) - self.live_texture_views < 1024, 'lab texture allocation count limit')
        # A standalone managed root also owns a host-visible copy of each
        # level and slice. Views and linear aliases do not own a second copy.
        charge = size * (2 if managed else 1)
        require(self.texture_bytes + charge <= self.texture_limit, 'lab texture byte limit')
        if linear and kind == 9:
            require(hasattr(self.lib, 'rm_buffer_texture_typed'), 'texture buffers require a newer backend')
            handle = vm.metal.checked(self.lib.rm_buffer_texture_typed(
                self.buffers[buf]['handle'], desc['pixelFormat'], w, h, desc['usage'], offset, pitch, kind))
        elif linear:
            handle = vm.metal.checked(self.lib.rm_buffer_texture(
                self.buffers[buf]['handle'], desc['pixelFormat'], w, h, desc['usage'], offset, pitch))
        elif placement:
            require(desc['storageMode'] in (0, 2), 'unsupported placed texture storage')
            heap_args = (*placement, *args[1:5], args[6], layers, kind)
            if kind == 7:
                require(hasattr(self.lib, 'rm_heap_texture_with_depth'),
                        'volume heap placement requires a newer backend')
                handle = vm.metal.checked(self.lib.rm_heap_texture_with_depth(*heap_args, samples, depth))
            elif samples > 1:
                handle = vm.metal.checked(self.lib.rm_heap_texture_with_samples(*heap_args, samples))
            else:
                handle = vm.metal.checked(self.lib.rm_heap_texture(*heap_args))
        elif swizzle != 0x05040302:
            handle = vm.metal.checked(self.lib.rm_texture_swizzle(*args, layers, kind, samples, depth, swizzle))
        elif kind == 7:
            handle = vm.metal.checked(self.lib.rm_texture_with_depth(*args, layers, kind, samples, depth))
        elif samples > 1:
            handle = vm.metal.checked(self.lib.rm_texture_with_samples(*args, layers, kind, samples))
        else:
            handle=vm.metal.checked(self.lib.rm_texture_typed(*args,layers,kind))
        try:
            ptr = vm.obj('MTLTexture', dict(desc, device=device))
            self.devices[ptr] = vm.ref(device, 1)
            self.textures[ptr] = handle
            self.texture_sizes[ptr] = charge
            self.texture_bytes += charge
            fmt = desc['pixelFormat']
            if fmt in BLOCK_BYTES:
                self.bc_textures[fmt] = self.bc_textures.get(fmt, 0) + 1
            if linear:
                self.buffer_textures[ptr] = vm.ref(buf, 1)
                self.linear_created += 1
                if desc['storageMode'] != requested:
                    self.linear_storage_overrides += 1
                    self.linear_override_sources[STORAGE_SOURCES[source]] += 1
            elif managed:
                self.managed_textures += 1
                self.managed_texture_bytes += size
                self.managed_texture_peak = max(self.managed_texture_peak, self.managed_texture_bytes)
            if type(self) is MetalABI and (gate := getattr(vm, 'native_gate', None)):
                gate.publish_texture_links(ptr, self.buffer_textures.get(ptr, 0), 0)
            return ptr
        except BaseException:
            vm.metal.destroy(handle)
            raise

    def _texture_view(self, parent, pixel, kind, level, levels, layer, layers, swizzle=None):
        vm = self.vm
        src = vm.handle(parent, 'MTLTexture')
        require(parent in self.textures, 'invalid texture view parent')
        require(len(self.textures) < self.texture_handle_limit, 'lab texture handle limit')
        require(pixel in VIEW_FORMATS and kind in (0, 1, 2, 3, 4, 5, 6, 8), 'unsupported view format or type')
        if pixel == 261:
            require(src['pixelFormat'] in (260, 261), 'stencil view requires Depth32Float_Stencil8')
        require((kind in (4, 8)) == (src.get('sampleCount', 1) > 1), 'view sample count differs')
        # ARM64 NSRange members are 64-bit. Validate before narrowing to the C ABI.
        require(0 <= level and 0 < levels and level + levels <= src['mipmapLevelCount'],
                'invalid view level range')
        require(0 <= layer and 0 < layers and layer + layers <= slices(src),
                'invalid view slice range')
        require((kind not in (0, 2, 4) or layers == 1) and (kind != 5 or layers == 6)
                and (kind != 6 or layers % 6 == 0), 'incompatible view slice count')
        desc = dict(src, pixelFormat=pixel, textureType=kind, mipmapLevelCount=levels,
                    width=max(1, src['width'] >> level), height=max(1, src['height'] >> level),
                    arrayLength=layers // 6 if kind in (5, 6) else layers,
                    parentTexture=parent, parentRelativeLevel=level, parentRelativeSlice=layer)
        args = (self.textures[parent], pixel, kind, level, levels, layer, layers)
        if swizzle is None:
            handle = vm.metal.checked(self.lib.rm_texture_view(*args))
        else:
            require(hasattr(self.lib, 'rm_texture_view_swizzle'), 'swizzle requires a newer backend')
            require(all(c <= 5 for c in swizzle.to_bytes(4, 'little')), 'invalid texture swizzle')
            desc['swizzle'] = swizzle
            handle = vm.metal.checked(self.lib.rm_texture_view_swizzle(*args, swizzle))
        try:
            ptr = vm.obj('MTLTexture', desc)
            self.devices[ptr] = vm.ref(src['device'], 1)
            vm.ref(parent, 1)
            self.textures[ptr] = handle
            self.texture_sizes[ptr] = 0  # The backing allocation is charged to the root.
            if parent in self.buffer_textures:
                self.buffer_textures[ptr] = self.buffer_textures[parent]
            self.texture_views_created += 1
            self.live_texture_views += 1
            self.peak_texture_views = max(self.peak_texture_views, self.live_texture_views)
            if type(self) is MetalABI and (gate := getattr(vm, 'native_gate', None)):
                gate.publish_texture_links(ptr, self.buffer_textures.get(ptr, 0), parent)
            return ptr
        except BaseException:
            vm.metal.destroy(handle)
            raise

    def release_texture(self, ptr):
        if ptr in self.textures:
            self._forget_storage(ptr)
            desc = self.vm.handle(ptr, 'MTLTexture')
            parent = desc.get('parentTexture')
            self.vm.metal.destroy(self.textures.pop(ptr))
            charge = self.texture_sizes.pop(ptr)
            self.texture_bytes -= charge
            self._unplace(ptr)
            self.vm.ref(self.devices.pop(ptr), -1)
            buf = self.buffer_textures.pop(ptr, 0)
            if parent:
                self.live_texture_views -= 1
                self.vm.ref(parent, -1)
            elif buf:
                self.vm.ref(buf, -1)
            elif desc['storageMode'] == 1:
                self.managed_texture_bytes -= charge // 2

    def _region(self, texture, region, level, address, pitch, write, layer=0, image_pitch=0):
        # MTLRegion is a six-word aggregate passed indirectly on Darwin ARM64.
        vm = self.vm
        if self._transfer is not None:
            vm.encoder.finish_present()
        desc = vm.handle(texture, 'MTLTexture')
        require(texture in self.textures, 'unknown Metal texture')
        require(desc['storageMode'] in (0, 1), 'private texture needs a blit')
        require(level < desc['mipmapLevelCount'], 'invalid texture level')
        require(0<=layer<slices(desc),'invalid texture slice')
        x, y, z, w, h, depth = region
        volume = desc.get('textureType') == 7
        require(min(x, y, z) >= 0 and min(w, h, depth) > 0 and
                x+w <= max(1, desc['width'] >> level) and
                y+h <= max(1, desc['height'] >> level) and
                z+depth <= (max(1, desc.get('depth', 1) >> level) if volume else 1),
                'invalid texture region')
        row,nrows,block=layout(desc['pixelFormat'],w,h)
        require(x%block==y%block==0,'unaligned texture region')
        length = (nrows-1)*pitch + row
        linear = self.buffer_textures.get(texture)
        limit = self.texture_limit if linear else 2**25
        require(row <= pitch <= 2**21 and length <= limit, 'invalid texture pitch')
        require((not image_pitch and depth == 1) or image_pitch >= length, 'invalid bytes per image')
        if depth > 1 or z:
            require(volume and hasattr(self.lib, 'rm_region_volume'), '3D regions require a newer backend')
            length += (depth-1)*image_pitch
            require(length <= self.texture_limit and address, 'invalid volume span')
        require(address or not write, 'missing source bytes')
        if linear:
            # CPU access goes through the buffer's CPU side. A managed
            # resource must not refresh its staging copy before a GPU sync.
            require(address or pitch == row, 'packed host readback required')
            dest = self._contents(linear)
            stride = desc['bufferBytesPerRow']
            offset = desc['bufferOffset'] + y*stride + x*PIXEL_BYTES[desc['pixelFormat']]
            require(dest and offset+(h-1)*stride+row <= vm.handle(linear, 'MTLBuffer')['length'],
                    'linear texture outside backing buffer')
            result = bytearray() if not address else None
            entry = self.buffers[linear]
            for i in range(h):
                buf_addr, user_addr = dest + offset + stride*i, address + pitch*i
                if write:
                    vm.uc.mem_write(buf_addr, bytes(vm.uc.mem_read(user_addr, row)))
                elif address:
                    vm.uc.mem_write(user_addr, bytes(vm.uc.mem_read(buf_addr, row)))
                else:
                    result.extend(vm.uc.mem_read(buf_addr, row))
            if write:
                if 'dirty' in entry:
                    self._modify_ranges(entry, ((offset+i*stride, offset+i*stride+row) for i in range(h)))
                self.linear_written += row*h
            else:
                self.linear_read += row*h
            return bytes(result) if result is not None else None
        # The title image is about 28 MiB. Bound each transfer to a stripe
        # of at most 2 MiB rather than mirroring the entire image in Python.
        rows = (2 << 20) // pitch
        result = bytearray() if not address else None
        stripes = (nrows+rows-1)//rows
        for stripe in range(depth*stripes):
            plane, index = divmod(stripe, stripes)
            start = index*rows
            offset = plane*image_pitch + start*pitch
            n = min(rows, nrows-start)
            size = (n-1)*pitch + row
            if address:
                # Preserve the caller's row padding on getBytes:.
                data = vm.uc.mem_read(address + offset, size)
            else:
                data = bytearray(size)
            ptr = (ct.c_ubyte * size).from_buffer(data)
            args = (self.textures[texture], write, level, x, y+start*block, w,
                    min(h-start*block,n*block), pitch, ptr, size)
            if z or depth > 1:
                vm.metal.checked(self.lib.rm_region_volume(*args, layer, z+plane, 1, 0))
            else:
                vm.metal.checked(self.lib.rm_region_slice(*args, layer)
                                 if desc.get('textureType') in (1,3,5,6) else self.lib.rm_region(*args))
            if result is not None:
                result.extend(data)
            elif not write:
                vm.uc.mem_write(address + offset, bytes(data))
        if write:
            vm.handle(texture, 'MTLTexture')['_cpuWritten'] = True
            self.uploads.append((texture, level, address, pitch, length))
            if not layer:
                vm.trace.append('Metal replaceRegion %dx%d level=%d pitch=%d' % (w, h, level, pitch))
        return bytes(result) if result is not None else None

    def readback(self, texture, layer=0):
        desc = self.vm.handle(texture, 'MTLTexture')
        w, h = desc['width'], desc['height']
        row,_,_=layout(desc['pixelFormat'],w,h)
        return self._region(texture, (0, 0, 0, w, h, 1), 0, 0, row, False, layer)

    def blit_readback(self, texture, layer=0, *, reuse=False, executor=None, defer_copy=False, queue=None):
        """A host verification transfer, independent of the guest's replaceRegion."""
        vm = self.vm
        desc = vm.handle(texture, 'MTLTexture')
        require(texture in self.textures, 'unowned texture')
        require(0<=layer<slices(desc),'invalid texture slice')
        device = vm.handle(desc['device'], 'MTLDevice')
        w, h = desc['width'], desc['height']
        row,rows,_=layout(desc['pixelFormat'],w,h)
        pitch = (row + 255) & ~255
        n = rows*pitch
        def encode(r, dst):
            r.op, r.a, r.b = 9, self.textures[texture], dst
            r.args[:6] = (0, pitch, n, w, h, 1)
            r.args[10] = layer

        raw = self._download(device, n, encode, drawable=desc['device'] if reuse else None,
                             row=row, pitch=pitch, executor=executor, defer_copy=defer_copy, queue=queue)
        if executor is not None or defer_copy:
            return None
        vm.trace.append('GPU texture download completed %dx%d' % (w, h))
        return raw

    def blit_buffer(self, buffer, offset, size):
        """Verify a bounded slice by copying it through a GPU blit encoder."""
        desc = self.vm.handle(buffer, 'MTLBuffer')
        require(0 <= offset and 0 < size <= 1 << 20 and offset + size <= desc['length'],
                'invalid Metal buffer readback range')
        require((offset | size) & 3 == 0, 'unaligned buffer copy')

        def encode(r, dst):
            r.op, r.a, r.b = 5, self.buffers[buffer]['handle'], dst
            r.args[:3] = (offset, 0, size)

        return self._download(self.vm.handle(desc['device'], 'MTLDevice'), size, encode)

    def _release_readback(self):
        current, self._readback = self._readback, None
        if current is not None:
            current[-1].close()

    def finish_download(self):
        """Join the private transfer before recycling its storage or handles."""
        receive, cmd, cache, slot = self._transfer
        self._transfer = None
        with slot[-1] as resources:
            try:
                raw, elapsed = receive()
            finally:
                self.vm.metal.destroy(cmd)
            if cache:
                self._readback = (*slot[:3], resources.pop_all())
            self.blit_status = 4
            return raw, elapsed

    def _download(self, device, n, encode, *, drawable=None, row=0, pitch=0, executor=None,
                  defer_copy=False, queue=None):
        vm, lib = self.vm, self.lib
        if getattr(self, '_transfer', None) is not None:
            vm.encoder.finish_present()
        require(not defer_copy or executor is None, 'ambiguous readback mode')
        deferred = executor is not None or defer_copy
        require(not deferred or drawable is not None, 'only a drawable may use deferred readback')
        require(queue is None or (deferred and queue), 'invalid drawable queue')
        self.blit_status = None
        # Cache a private queue only for standalone transfers. A borrowed
        # guest handle may be retired or replaced between two presentations.
        # The command retains its queue internally through completion.
        cache = drawable is not None and 0 < n <= 16 << 20
        key = drawable, device, n, queue is None
        if cache and self._readback is not None and self._readback[0] != key:
            self._release_readback()
        reuse = cache and self._readback is not None
        if reuse:
            _, private, dst, resources = self._readback
            self._readback = None
        else:
            resources = ExitStack()
        with resources as cleanup:
            if not reuse:
                private = None
                if queue is None:
                    private = vm.metal.checked(lib.rm_object(device, 1, 64))
                    cleanup.callback(vm.metal.destroy, private)
                dst = vm.metal.checked(lib.rm_buffer(device, n, 0, None))
                cleanup.callback(vm.metal.destroy, dst)
            # Keep the private destination out of circulation until the
            # immutable copy completes, including on the worker path.
            records = (Record * 3)()
            records[0].op, records[2].op = 1, 4
            encode(records[1], dst)
            cmd = vm.metal.checked(lib.rm_record(private if queue is None else queue, records, len(records)))
            try:
                vm.metal.checked(commit_for_wait(lib, cmd))
                args = (vm.metal, lib, cmd, dst, n, row, pitch)
                if deferred:
                    try:
                        # FIFO commit order on the producer queue fences reuse.
                        # Scheduled status alone does not guarantee submission
                        # to Vulkan. A different queue needs a completion wait.
                        # For a scheduled present, leave the host copy for
                        # the next commit. ctypes holds the GIL during the
                        # copy, so doing it earlier can stall guest recording.
                        receive = (partial(_copy_download, *args) if defer_copy else
                                   executor.submit(_copy_download, *args).result)
                    except BaseException:
                        vm.metal.checked(lib.rm_wait(cmd, False))
                        raise
                    self._transfer = receive, cmd, cache, (key, private, dst, cleanup.pop_all())
                    return None
                raw, _ = _copy_download(*args)
                self.blit_status = 4
            finally:
                if getattr(self, '_transfer', None) is None:
                    vm.metal.destroy(cmd)
            if cache:
                self._readback = key, private, dst, cleanup.pop_all()
            return raw

    def _copy_textures(self, cmd, state, op, args):
        vm = self.vm
        src, dst = args[0], args[1 if op == COPY_ALL else 3]
        require(src in self.textures and dst in self.textures, 'bad blit texture')
        a, b = (vm.handle(t, 'MTLTexture') for t in (src, dst))
        require(a['device'] == b['device'] == state['device'], 'wrong blit device')
        require(a['pixelFormat'] == b['pixelFormat'] and a.get('sampleCount', 1) == b.get('sampleCount', 1),
                'incompatible blit textures')

        def extent(desc, level):
            return (max(1, desc['width'] >> level), max(1, desc['height'] >> level),
                    max(1, desc.get('depth', 1) >> level))

        if op == COPY_ALL:
            s = t = m = n = 0
            # Only one chain can skip leading levels. A common 1x1
            # tail alone does not make two base dimensions compatible.
            if extent(a, 0) != extent(b, 0):
                m = next((i for i in range(1, a['mipmapLevelCount']) if extent(a, i) == extent(b, 0)), 0)
                if not m:
                    n = next((i for i in range(1, b['mipmapLevelCount']) if extent(b, i) == extent(a, 0)), 0)
            count = min(slices(a), slices(b))
            levels = min(a['mipmapLevelCount']-m, b['mipmapLevelCount']-n)
        else:
            _, s, m, _, t, n = args[:6]
            count, levels = struct.unpack('<QQ', vm.uc.mem_read(vm.uc.reg_read(SP), 16))
        require(0 < count and 0 <= s <= slices(a)-count and 0 <= t <= slices(b)-count,
                'bad blit slice range')
        require(0 < levels and 0 <= m <= a['mipmapLevelCount']-levels and 0 <= n <= b['mipmapLevelCount']-levels,
                'bad blit level range')
        require(extent(a, m) == extent(b, n), 'incompatible blit mip dimensions')
        require(len(state['records']) + count*levels < 65536, 'too many blit records')

        def root(ptr, desc, layer, level):
            while desc.get('parentTexture'):
                layer += desc['parentRelativeSlice']
                level += desc['parentRelativeLevel']
                ptr = desc['parentTexture']
                desc = vm.handle(ptr, 'MTLTexture')
            return ptr, layer, level

        ar, ar_layer, ar_level = root(src, a, s, m)
        br, br_layer, br_level = root(dst, b, t, n)
        require(ar != br or abs(ar_layer-br_layer) >= count or abs(ar_level-br_level) >= levels,
                'overlapping blit subresources')
        vm.encoder._hold(cmd, src)
        vm.encoder._hold(cmd, dst)
        for i in range(levels):
            w, h, depth = extent(a, m+i)
            require(depth == 1 or hasattr(self.lib, 'rm_region_volume'), '3D copies require a newer backend')
            for j in range(count):
                record = Record(op=7, slot=depth if depth > 1 else 0, a=self.textures[src], b=self.textures[dst])
                record.args[:] = 0, 0, 0, m+i, s+j, 0, 0, 0, n+i, t+j, w, h
                state['records'].append(record)
        # A completed blit to level zero may be the drawable's last writer.
        if not n and not t:
            state.setdefault('targets', set()).add(dst)
        return 0

    def _aligned_aspect_copy(self, cmd, state, rec, desc, row, rows):
        # Depth/stencil copies need four-byte offsets in Vulkan, even
        # when the Metal aspect is only one or two bytes wide. Preserve
        # padding and order on the GPU, including writes earlier in this
        # command buffer. Do not peek at a potentially private buffer.
        off, pitch, stride, _, _, depth = rec.args[:6]
        if desc['pixelFormat'] not in (250, 252, 260, 261) or (
                off % 4 == 0 and (depth == 1 or stride % 4 == 0)):
            return False
        records = state['records']
        require(len(records) + depth*rows + 1 < 65536, 'too many aligned aspect copies')
        plane = (row * rows + 3) & -4
        scratch = self._buffer(state['device'], plane * depth, 32)
        # Transfer the +1 directly to the command, even on queues using
        # unretained guest references. The guest cannot own the scratch.
        self.vm.encoder.active[cmd].add(scratch)
        temporary = self.buffers[scratch]['handle']
        upload = rec.op == 8
        endpoint = rec.a if upload else rec.b
        if upload:
            rec.a = temporary
        else:
            rec.b = temporary
        rec.args[:3] = 0, row, plane if depth > 1 else 0
        if not upload:
            records.append(rec)
        for z in range(depth):
            for y in range(rows):
                src = off + z*stride + y*pitch
                dst = z*plane + y*row
                copy = Record(op=5, a=endpoint if upload else temporary,
                              b=temporary if upload else endpoint)
                copy.args[:3] = (src, dst, row) if upload else (dst, src, row)
                records.append(copy)
        if upload:
            records.append(rec)
        return True

    def _blit(self, receiver, cmd, op, args):
        vm = self.vm
        state = vm.handle(cmd, 'MTLCommandBuffer')
        require(state['encoder'] == receiver and not state['status'], 'inactive blit encoder')
        if op in ('waitForFence:', 'updateFence:'):
            return vm.encoder.encode_fence(cmd, state, op, args)
        if op in ('pushDebugGroup:', 'popDebugGroup', 'insertDebugSignpost:'):
            return vm.encoder.debug_marker(state, op, args)
        records = state['records']
        require(len(records) < 65536, 'too many blit records')
        if op == 'endEncoding':
            vm.encoder.finish_debug_groups(state, 'blit')
            records.append(Record(op=4))
            state['encoder'] = 0
            return 0
        if op in ('optimizeContentsForGPUAccess:', 'optimizeContentsForCPUAccess:'):
            # These are placement advice. The Vulkan allocator already selected
            # a tiling and memory type, and transitions happen on first use.
            texture = vm.handle(args[0], 'MTLTexture')
            require(texture['device'] == state['device'], 'blit hint for another device')
            return 0
        if op in ('synchronizeResource:', 'synchronizeTexture:slice:level:'):
            ptr = args[0]
            partial = op == 'synchronizeTexture:slice:level:'
            if ptr in self.textures:
                tex = vm.handle(ptr, 'MTLTexture')
                require(tex['device'] == state['device'] and tex['storageMode'] == 1,
                        'synchronization requires a managed texture on this device')
                if partial:
                    layer, level = args[1:3]
                    require(0 <= layer < slices(tex) and 0 <= level < tex['mipmapLevelCount'],
                            'invalid managed texture slice or level')
                if ptr not in self.buffer_textures:
                    vm.encoder._hold(cmd, ptr)
                    rec = Record(op=49 if partial else 48, a=self.textures[ptr])
                    if partial:
                        rec.args[:2] = layer, level
                    records.append(rec)
                    state.setdefault('textureDownloads', []).append(
                        texture_size(tex, level if partial else None))
                    return 0
                # The texture may name only part of a much larger allocation.
                # Copy exactly its texels, even when GPU writes to the rest of
                # the buffer precede this command. Packed whole-buffer aliases
                # retain their existing buffer digest and transfer accounting.
                backing = self.buffer_textures[ptr]
                offset, pitch = tex['bufferOffset'], tex['bufferBytesPerRow']
                size = texture_size(tex)
                if offset or size != vm.handle(backing, 'MTLBuffer')['length']:
                    vm.encoder._hold(cmd, ptr)
                    rec = Record(op=9, a=self.textures[ptr], b=self.buffers[backing]['staging'])
                    rec.args[:6] = offset, pitch, 0, tex['width'], tex['height'], 1
                    records.append(rec)
                    state.setdefault('textureDownloads', []).append(size)
                    self.linear_syncs += 1
                    return 0
            else:
                require(not partial, 'texture synchronization requires a texture')
            if ptr in self.buffer_textures:
                ptr = self.buffer_textures[ptr]
                self.linear_syncs += 1
            desc = vm.handle(ptr, 'MTLBuffer')
            require(desc['device'] == state['device'] and desc['storageMode'] == 1,
                    'synchronizeResource requires a managed buffer on this device')
            vm.encoder._hold(cmd, ptr)
            entry = self.buffers[ptr]
            # Keep the copy at this exact point in the blit stream.
            copy = Record(op=5, a=entry['handle'], b=entry['staging'])
            copy.args[2] = desc['length']
            records.append(copy)
            state.setdefault('downloads', []).append((ptr, desc['length']))
            return 0
        if op=='copyFromBuffer:sourceOffset:toBuffer:destinationOffset:size:':
            src,so,dst,do,n=args[:5]
            for ptr,off in ((src,so),(dst,do)):
                desc=vm.handle(ptr,'MTLBuffer')
                require(desc['device']==state['device'] and n and off+n<=desc['length'],
                        'invalid buffer blit range')
                vm.encoder._hold(cmd,ptr)
            record=Record(op=5,a=self.buffers[src]['handle'],b=self.buffers[dst]['handle'])
            record.args[:3]=so,do,n
            records.append(record)
            return 0
        if op=='fillBuffer:range:value:':
            ptr,off,n,byte=args[:4]
            desc=vm.handle(ptr,'MTLBuffer')
            require(desc['device']==state['device'] and n and off+n<=desc['length'],
                    'invalid buffer fill range')
            vm.encoder._hold(cmd,ptr)
            record=Record(op=6,slot=byte&255,a=self.buffers[ptr]['handle'])
            record.args[:2]=off,n
            records.append(record)
            return 0
        if op=='generateMipmapsForTexture:':
            tex=args[0]
            require(vm.handle(tex,'MTLTexture')['device']==state['device'],'wrong blit device')
            vm.encoder._hold(cmd,tex)
            records.append(Record(op=10,a=self.textures[tex]))
            return 0
        if op in (COPY_ALL, COPY_RANGE):
            return self._copy_textures(cmd, state, op, args)
        option = 0
        if op in (UPLOAD+'options:', DOWNLOAD+'options:'):
            # Both selectors put the final NSUInteger after three stack arguments.
            option = int.from_bytes(vm.uc.mem_read(vm.uc.reg_read(SP)+24, 8), 'little')
            require(option in (0, 1, 2), 'unsupported texture blit options')
            op = op[:-len('options:')]
        if op in (COPY_IMAGE, DOWNLOAD):
            tex, layer, level, origin, size, target = args[:6]
            tail = struct.unpack('<3Q', vm.uc.mem_read(vm.uc.reg_read(SP), 24))
            xyz = struct.unpack('<3Q', vm.uc.mem_read(origin, 24))
            w, h, depth = struct.unpack('<3Q', vm.uc.mem_read(size, 24))

            def place(t, m, s, pos):
                x, y, z = pos
                desc = vm.handle(t, 'MTLTexture')
                require(t in self.textures and desc['device'] == state['device'], 'bad blit texture')
                require(m < desc['mipmapLevelCount'] and s < slices(desc), 'bad blit subresource')
                require(w and h and depth and z+depth <= max(1, desc.get('depth', 1) >> m) and
                        x+w <= max(1, desc['width'] >> m) and y+h <= max(1, desc['height'] >> m),
                        'bad blit extent')
                return (*pos, m, s)

            if op == COPY_IMAGE:
                dst_layer, dst_level, dst_origin = tail
                dst_pos = struct.unpack('<3Q', vm.uc.mem_read(dst_origin, 24))
                original = w, h
                w, h = bc_copy_extent(vm.handle(tex, 'MTLTexture'), level, xyz,
                                      vm.handle(target, 'MTLTexture'), dst_level, dst_pos, w, h)
            src = place(tex, level, layer, xyz)
            if op == COPY_IMAGE:
                require(depth == 1 or hasattr(self.lib, 'rm_region_volume'), '3D copies require a newer backend')
                dst = place(target, dst_level, dst_layer, dst_pos)
                if (w, h) != original:
                    self.bc_padded_blits += 1
                rec = Record(op=7, slot=depth if depth > 1 else 0, a=self.textures[tex], b=self.textures[target])
                rec.args[:] = *src, *dst, w, h
            else:
                off, pitch, image_pitch = tail
                buf = vm.handle(target, 'MTLBuffer')
                row, rows, _, _ = blit_layout(vm.handle(tex, 'MTLTexture'), w, h, option)
                require(buf['device'] == state['device'] and target in self.buffers and pitch >= row
                        and off + transfer_bytes(row, rows, pitch, depth, image_pitch) <= buf['length'],
                        'bad download range')
                rec = Record(op=9, a=self.textures[tex], b=self.buffers[target]['handle'])
                rec.args[:] = off, pitch, image_pitch, w, h, depth, *src, option
            vm.encoder._hold(cmd, tex)
            vm.encoder._hold(cmd, target)
            if op == COPY_IMAGE or not self._aligned_aspect_copy(
                    cmd, state, rec, vm.handle(tex, 'MTLTexture'), row, rows):
                records.append(rec)
            if op == COPY_IMAGE and not dst_level and not dst_layer:
                state.setdefault('targets', set()).add(target)
            return 0
        if op != UPLOAD:
            return NotImplemented
        # Darwin arm64 passes MTLSize and MTLOrigin indirectly. The last
        # three arguments follow x7 on the caller's guest stack.
        buf, off, pitch, image_pitch, size, tex = args[:6]
        layer, level, origin = struct.unpack('<3Q', vm.uc.mem_read(vm.uc.reg_read(SP), 24))
        w, h, depth = struct.unpack('<3Q', vm.uc.mem_read(size, 24))
        x, y, z = struct.unpack('<3Q', vm.uc.mem_read(origin, 24))
        src, dst = vm.handle(buf, 'MTLBuffer'), vm.handle(tex, 'MTLTexture')
        require(src['device'] == dst['device'] == state['device'], 'cross-device blit')
        require(buf in self.buffers and tex in self.textures, 'unknown blit resource')
        require(layer < slices(dst) and level < dst['mipmapLevelCount'],
                'invalid texture slice or level')
        require(w and h and depth and z+depth <= max(1, dst.get('depth', 1) >> level) and
                x+w <= max(1, dst['width'] >> level) and
                y+h <= max(1, dst['height'] >> level), 'invalid blit region')
        row, rows, block, bpp = blit_layout(dst, w, h, option)
        require(x%block==y%block==0,'unaligned blit region')
        length = transfer_bytes(row, rows, pitch, depth, image_pitch)
        require(not (off % bpp or pitch % bpp) and row <= pitch <= 2**21 and
                off+length <= src['length'],
                'invalid blit buffer layout')
        vm.encoder._hold(cmd, buf)
        vm.encoder._hold(cmd, tex)
        upload = Record(op=8, a=self.buffers[buf]['handle'], b=self.textures[tex])
        upload.args[:] = off, pitch, image_pitch, w, h, depth, x, y, z, level, layer, option
        if not self._aligned_aspect_copy(cmd, state, upload, dst, row, rows):
            records.append(upload)
        if not layer and not level:
            state.setdefault('targets', set()).add(tex)
        return 0

    def send(self, receiver, selector, args):
        vm = self.vm
        obj = vm.objects.get(receiver)
        if not obj:
            return NotImplemented
        kind, value, _ = obj
        if kind not in ('Class', 'MTLTextureDescriptor', 'MTLDevice', 'MTLTexture', 'MTLBuffer',
                        'MTLHeapDescriptor','MTLHeap',
                        'MTLCommandBuffer', BLIT):
            return NotImplemented
        op = selector if isinstance(selector, str) else vm.text(selector)
        if ((kind == 'MTLBuffer' and op in ('heap', 'storageMode') and receiver in self.buffers
                or kind == 'MTLHeap' and op == 'size' and receiver in self.heaps)
                and type(self) is MetalABI and type(obj) is getattr(vm, 'native_resource_type', None)
                and obj.slot is not None and obj.slot.storage_info):
            vm.native_gate.capture_resource_method(receiver, op, obj)
        if kind in ('MTLBuffer', 'MTLTexture', 'MTLHeap') and op == 'setPurgeableState:':
            # Keep storage until ordinary release. In-flight commands can
            # still reference a resource after the owner discards its data.
            desired = args[0]
            require(1 <= desired <= 4, 'invalid purgeable state')
            previous = value.get('purgeableState', 2)
            if desired != 1:
                value['purgeableState'] = desired
            return previous
        if kind == 'Class' and value == 'MTLHeapDescriptor' and op in ('alloc', 'allocWithZone:', 'new'):
            ptr = vm.objc.alloc_instance(receiver)
            return self.send(ptr, 'init', ()) if op == 'new' else ptr
        if kind=='MTLHeapDescriptor':
            if op=='init':
                obj[1]=dict(size=0,storageMode=2,type=0,cpuCacheMode=0,hazardTrackingMode=0)
                return receiver
            require(value is not None, 'uninitialized heap descriptor')
            if op in value:return value[op]
            if op.startswith('set') and op.endswith(':'):
                key=op[3].lower()+op[4:-1]
                if key in value:
                    value[key]=args[0]
                    return 0
        if kind=='MTLDevice' and op=='newHeapWithDescriptor:':
            self._bind()
            desc=vm.handle(args[0],'MTLHeapDescriptor')
            require(desc['storageMode'] in (0, 2) and desc['type'] in (0,1)
                    and desc['cpuCacheMode'] in ((0, 1) if desc['storageMode'] == 0 else (0,))
                    and desc['hazardTrackingMode'] in (0,1,2),'unsupported Metal heap mode')
            size=desc['size']
            require(0<size and self.heap_bytes+size<=self.heap_limit,'Metal heap byte limit')
            shared = desc['storageMode'] == 0
            create = getattr(self.lib, 'rm_shared_heap', None) if shared else self.lib.rm_private_heap
            require(create is not None, 'shared heaps require an updated Vulkan backend')
            create.argtypes, create.restype = [P, Q], P
            handle=vm.metal.checked(create(value,size))
            p=vm.obj('MTLHeap',dict(desc,device=receiver,ranges={}))
            self.devices[p]=vm.ref(receiver,1)
            self.heaps[p]=handle
            if type(self) is MetalABI and (gate := getattr(vm, 'native_gate', None)):
                gate.publish_storage(p)
            self.heap_bytes+=size
            self.heap_creates += 1
            self.shared_heap_creates += int(shared)
            self.heap_peak = max(self.heap_peak, self.heap_bytes)
            vm.trace.append('Metal %s heap %d bytes type %d'%('shared' if shared else 'private',size,desc['type']))
            return p
        if kind=='MTLHeap':
            if op in ('newTextureWithDescriptor:','newTextureWithDescriptor:offset:',
                      'newBufferWithLength:options:','newBufferWithLength:options:offset:'):
                return self._place(receiver,value,op,args)
            if op in value and op!='ranges':return value[op]
        if kind == 'MTLCommandBuffer' and op in ('blitCommandEncoder', 'blitCommandEncoderWithDescriptor:') and 'records' in value:
            if op == 'blitCommandEncoderWithDescriptor:' and args[0]:
                desc = vm.handle(args[0], 'MTLBlitPassDescriptor')
                require(desc == {}, 'unsupported blit pass attachments')
            require(not value['status'] and not value['encoder'] and receiver in vm.encoder.active,
                    'command buffer unavailable for blit')
            require(len(value['records']) < 65535, 'too many blit records')
            value['records'].append(Record(op=1))
            value['encoder'] = vm.encoder.make_encoder(BLIT, receiver)
            return value['encoder']
        if kind == BLIT:
            if op == 'device':
                return vm.handle(value, 'MTLCommandBuffer')['device']
            if op in ('label', 'setLabel:', 'retain', 'release', 'autorelease', 'class', 'retainCount'):
                return NotImplemented
            return self._blit(receiver, value, op, args)
        if kind=='MTLDevice' and op in ('heapTextureSizeAndAlignWithDescriptor:', 'heapBufferSizeAndAlignWithLength:options:'):
            from unicorn.arm64_const import UC_ARM64_REG_X1
            out=(Q*2)()
            self._bind()
            if op.startswith('heapTexture'):self._texture(receiver,args[0],out)
            else:
                vm.metal.checked(self.lib.rm_buffer_requirements(value,args[0],args[1],out))
                if (args[1] >> 4) & 15 == 0:
                    out[0] = (out[0] + self.page_size - 1) & -self.page_size
                    out[1] = max(out[1], self.page_size)
                if gate := getattr(vm, 'native_gate', None):
                    gate.capture_heap_query(receiver, args[0], args[1], out[0], out[1])
            vm.uc.reg_write(UC_ARM64_REG_X1,out[1])
            return out[0]
        if kind == 'MTLDevice' and op in (
                'newDefaultLibrary', 'newDefaultLibraryWithBundle:error:',
                'newLibraryWithFile:error:', 'newLibraryWithURL:error:'):
            return self._file_library(receiver, op, args)
        if kind == 'MTLDevice' and op == 'newLibraryWithData:error:':
            data = getattr(vm.extension, 'dispatch_data', None)
            if data is None:
                return NotImplemented
            raw = data.bytes(args[0]) if args[0] else None
            return self._binary_library(receiver, raw, args[1], from_file=False)
        if kind == 'MTLDevice' and op == 'newBufferWithLength:options:':
            return self._buffer(receiver, args[0], args[1])
        if kind == 'MTLDevice' and op == 'minimumTextureBufferAlignmentForPixelFormat:':
            self._bind()
            require(args[0] in PIXEL_BYTES and hasattr(self.lib, 'rm_texel_buffer_alignment'),
                    'unsupported texture buffer format or backend')
            return vm.metal.checked(self.lib.rm_texel_buffer_alignment(value, args[0]))
        if kind == 'MTLDevice' and op == 'minimumLinearTextureAlignmentForPixelFormat:':
            require(args[0] in PIXEL_BYTES, 'invalid linear texture format')
            self._linear_api()
            return vm.metal.checked(self.lib.rm_linear_texture_alignment(value, args[0]))
        if kind == 'MTLDevice' and op == 'newBufferWithBytesNoCopy:length:options:deallocator:':
            return self._borrow(receiver, *args[:4])
        if kind == 'MTLDevice' and op == 'newBufferWithBytes:length:options:':
            require(args[0], 'missing buffer contents')
            return self._buffer(receiver, args[1], args[2], args[0])
        if kind in ('MTLTexture', 'MTLBuffer') and op in ('heap', 'heapOffset'):
            return value.get(op, 0)
        if op == 'allocatedSize' and kind == 'MTLTexture':
            # Report the resource bytes charged by this ABI, not driver-private
            # metadata. Texture views and buffer aliases share their backing.
            return value.get(op, self.texture_sizes.get(receiver, 0))
        if kind == 'MTLBuffer' and receiver in self.buffers:
            if op == 'allocatedSize':
                return value.get(op, self.buffers[receiver]['size'])
            if op == 'newTextureWithDescriptor:offset:bytesPerRow:':
                return self._texture(value['device'], args[0], linear=(receiver, args[1], args[2]))
            if op == 'didModifyRange:':
                offset, length = args[:2]
                require(value['storageMode'] in (0, 1) and offset + length <= value['length'],
                        'invalid modified buffer range')
                self._modify(self.buffers[receiver], offset, length)
                return 0
            if op in ('contents', 'length') and (op == 'contents' or op in value):
                result = self._contents(receiver) if op == 'contents' else value[op]
                entry = self.buffers[receiver]
                if (type(self) is MetalABI and type(obj) is getattr(vm, 'native_resource_type', None)
                        and obj.slot is not None and obj.slot.storage_info and not entry.get('borrowed')
                        and type(result) is int and 0 < result < 1 << 64):
                    if op == 'length':
                        obj.slot.guest_length = result
                    elif entry.get('_worker_mapping', (0,))[0] == result:
                        obj.slot.guest_address = result
                    else:
                        return result
                    vm.native_gate.capture_resource_method(receiver, op, obj)
                return result
            if op in value:
                return value[op]
        if kind == 'Class' and value == 'MTLTextureDescriptor':
            if op in ('alloc', 'allocWithZone:', 'new'):
                p = vm.objc.alloc_instance(receiver)
                if op == 'new':
                    vm.objects[p][1] = TEXTURE_DEFAULTS.copy()
                return p
            if op == 'textureBufferDescriptorWithPixelFormat:width:resourceOptions:usage:':
                pixel, w, options, usage = args[:4]
                require(pixel in PIXEL_BYTES and pixel not in (250, 252, 260) and
                        1 <= w <= 1 << 27 and not usage & ~0x33, 'invalid texture buffer descriptor')
                desc = dict(TEXTURE_DEFAULTS, pixelFormat=pixel, width=w, textureType=9,
                            usage=usage, _storageSource=2)
                set_options(desc, options)
                p = vm.objc.alloc_instance(receiver)
                vm.objects[p][1] = desc
                return vm.autorelease(p)
            if op == TEX_CUBE:
                pixel, w, mip = args[:3]
                h = w
            elif op == TEX_2D:
                pixel, w, h, mip = args[:4]
            else:
                return NotImplemented
            if pixel not in FORMATS:
                return NotImplemented
            require(1 <= w <= 8192 and 1 <= h <= 8192, 'invalid texture size')
            levels = max(w, h).bit_length() if mip & 1 else 1
            p = vm.objc.alloc_instance(receiver)
            vm.objects[p][1] = dict(TEXTURE_DEFAULTS, pixelFormat=pixel, width=w, height=h,
                                    mipmapLevelCount=levels, textureType=5 if op == TEX_CUBE else 2)
            return vm.autorelease(p)
        if kind == 'MTLTextureDescriptor':
            if op == 'init':
                require(value is None, 'descriptor already initialized')
                obj[1] = TEXTURE_DEFAULTS.copy()
                return receiver
            if op in ('copy', 'copyWithZone:'):
                require(value is not None, 'uninitialized texture descriptor')
                p = vm.objc.alloc_instance(vm.objc.cls(kind))
                vm.objects[p][1] = value.copy()
                return p
            if op == 'setSwizzle:':
                swizzle = args[0] & 0xffffffff
                require(all(c <= 5 for c in swizzle.to_bytes(4, 'little')), 'invalid texture swizzle')
                value['swizzle'] = swizzle
                return 0
            if op == 'setResourceOptions:':
                require(value is not None, 'uninitialized texture descriptor')
                set_options(value, args[0])
                value['_storageSource'] = 2
                return 0
            if op in TEXTURE_SETTERS:
                key, valid = TEXTURE_SETTERS[op]
                require(value is not None and args[0] in valid, 'unsupported texture %s=%s'%(key,args[0]))
                value[key] = args[0]
                if key == 'storageMode':
                    value['_storageSource'] = 1
                return 0
        if kind == 'MTLDevice' and op == 'newTextureWithDescriptor:':
            return self._texture(receiver, args[0])
        if kind in ('MTLTextureDescriptor', 'MTLTexture') and isinstance(value, dict):
            if op == 'resourceOptions':
                return resource_options(value)
            if op in TEXTURE_DEFAULTS:
                if (kind == 'MTLTexture' and op in ('pixelFormat', 'width', 'height')
                        and type(self) is MetalABI and type(obj) is getattr(vm, 'native_resource_type', None)
                        and obj.slot is not None and obj.slot.storage_info and obj.slot.texture_buffer):
                    vm.native_gate.capture_resource_method(receiver, op, obj)
                return value.get(op, TEXTURE_DEFAULTS[op])
            if kind == 'MTLTexture' and op in ('buffer', 'parentTexture'):
                if (type(self) is MetalABI and type(obj) is getattr(vm, 'native_resource_type', None)
                        and obj.slot is not None and obj.slot.texture_buffer):
                    vm.native_gate.capture_resource_method(receiver, op, obj)
                return value.get(op, 0)
            if kind == 'MTLTexture' and op in ('bufferOffset', 'bufferBytesPerRow'):
                return value.get(op, 0)
            if op in value and op != '_storageSource':
                return value[op]
        if kind == 'MTLTexture':
            if op in ('isFramebufferOnly', 'framebufferOnly'):
                return value.get('framebufferOnly', 0)
            if op == 'newTextureViewWithPixelFormat:textureType:levels:slices:swizzle:':
                # A pair of NSRanges consumes x4..x7. Darwin packs the four
                # one-byte channel enums in the next stack argument.
                packed, = struct.unpack('<I', vm.uc.mem_read(vm.uc.reg_read(SP), 4))
                return self._texture_view(receiver, *args[:6], swizzle=packed)
            if op == 'newTextureViewWithPixelFormat:textureType:levels:slices:':
                return self._texture_view(receiver, *args[:6])
            if op == 'newTextureViewWithPixelFormat:':
                return self._texture_view(receiver, args[0], value.get('textureType', 2),
                                          0, value['mipmapLevelCount'], 0, slices(value))
            if op in ('parentRelativeLevel', 'parentRelativeSlice'):
                return 0  # View properties are returned by the descriptor lookup above.
            if op == 'replaceRegion:mipmapLevel:slice:withBytes:bytesPerRow:bytesPerImage:':
                ptr, level, layer, source, pitch, image_pitch = args[:6]
                region = struct.unpack('<6Q', vm.uc.mem_read(ptr, 48))
                require(source, 'missing texture bytes')
                self._region(receiver, region, level, source, pitch, True, layer, image_pitch)
                return 0
            if op == 'getBytes:bytesPerRow:bytesPerImage:fromRegion:mipmapLevel:slice:':
                dest, pitch, image_pitch, ptr, level, layer = args[:6]
                region = struct.unpack('<6Q', vm.uc.mem_read(ptr, 48))
                require(dest, 'missing output bytes')
                self._region(receiver, region, level, dest, pitch, False, layer, image_pitch)
                return 0
            if op == 'replaceRegion:mipmapLevel:withBytes:bytesPerRow:':
                ptr, level, source, pitch = args[:4]
                region = struct.unpack('<6Q', vm.uc.mem_read(ptr, 48))
                require(source, 'missing texture bytes')
                self._region(receiver, region, level, source, pitch, True)
                return 0
            if op == 'getBytes:bytesPerRow:fromRegion:mipmapLevel:':
                dest, pitch, ptr, level = args[:4]
                region = struct.unpack('<6Q', vm.uc.mem_read(ptr, 48))
                require(dest, 'missing output bytes')
                self._region(receiver, region, level, dest, pitch, False)
                return 0
        return NotImplemented
