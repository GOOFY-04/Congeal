"""Synchronous native import bridge for trusted ARM64 guests on Windows."""
from collections import Counter
import ctypes as ct
from functools import lru_cache
from pathlib import Path
import time

import unicorn as u
from unicorn.arm64_const import UC_ARM64_REG_PC as PC, UC_ARM64_REG_X0 as X0, UC_ARM64_REG_LR as LR
from unicorn.arm64_const import UC_ARM64_REG_S0 as S0, UC_ARM64_REG_D0 as D0
from unicorn.unicorn_py3.unicorn import uclib, uccallback

from image import require
from math_abi import parameters
from metal_abi import TEXTURE_DEFAULTS, TEXTURE_QUERIES
from slice_clock import build

P, Q, U, I = ct.c_void_p, ct.c_uint64, ct.c_uint32, ct.c_int
SINGLE, BINARY, MATH, UNARY, SERVICE, HASH, NIL_ARC, STORE = 1, 2, 4, 8, 16, 32, 64, 128
ARC_OFFER, TLV, LDEXP, SINCOS = 256, 512, 1024, 2048
MUTEX, UNFAIR, RESIZE, ZEROED = 4096, 8192, 16384, 32768
TSD, FREAD, UPTIME = 65536, 131072, 262144
RW_LOCK, THREAD_IDENTITY, VECTOR = 524288, 1048576, 2097152
SHORT_FORMAT = 8388608
TLV_SLOTS = 128  # Keep the mask in guest_gate.c in sync.
TLVTable = Q * (TLV_SLOTS * 3)
WORKER_OBJC = 4194304  # Worker-only predicate, never a general service route.
VECTOR_OPS = {'vDSP_vadd': 1, 'vDSP_maxv': 2, 'vDSP_vsmul': 3}
NSEC_TIME, WALL_TIME, TIME_SPEC, ARC_UNSAFE_CLAIM = 67108864, 134217728, 268435456, 536870912
PATTERN16 = 1 << 30
BULK_MEMORY = RESIZE | ZEROED
CLOCK_KINDS = (UPTIME, NSEC_TIME, WALL_TIME, TIME_SPEC)
NON_MATH = (*CLOCK_KINDS, TLV, MUTEX, UNFAIR, RESIZE, ZEROED, TSD, FREAD, RW_LOCK, THREAD_IDENTITY,
            VECTOR, SHORT_FORMAT, ARC_UNSAFE_CLAIM, PATTERN16, BULK_MEMORY)
LOCK_OPS = {'pthread_mutex_lock': (MUTEX, 1), 'pthread_mutex_unlock': (MUTEX, -1),
            'pthread_mutex_trylock': (MUTEX, 2),
            'os_unfair_lock_lock': (UNFAIR, 1), 'os_unfair_lock_unlock': (UNFAIR, -1),
            'os_unfair_lock_trylock': (UNFAIR, 2),
            'pthread_rwlock_rdlock': (RW_LOCK, 0), 'pthread_rwlock_tryrdlock': (RW_LOCK, 0),
            'pthread_rwlock_wrlock': (RW_LOCK, 1), 'pthread_rwlock_trywrlock': (RW_LOCK, 1),
            'pthread_rwlock_unlock': (RW_LOCK, -1),
            'pthread_self': (THREAD_IDENTITY, 0), 'pthread_mach_thread_np': (THREAD_IDENTITY, 1)}
# Restrict direct Swift exports to scalar arguments. The raw-buffer
# overload and all calls with guest object references stay in the VM.
HASH_ARITY = {
    '$ss6HasherV5_hash4seed_S2i_s6UInt64VtFZ': 2,
    '$ss6HasherV5_hash4seed5bytes5countS2i_s6UInt64VSitFZ': 3,
}
OBJC_CALLS = frozenset(('objc_msgSend', 'objc_msgSendSuper2', 'objc_retain', 'objc_release',
                        'objc_autorelease', 'objc_autoreleaseReturnValue', 'objc_retainAutoreleasedReturnValue',
                        'objc_autoreleasePoolPush', 'objc_autoreleasePoolPop', 'objc_opt_self'))

# These services use the same checked guest ABI as the ordinary import path.
# Only the transfer of x0..x7 and the scalar return goes through the C bridge.
SWIFT_CALLS = frozenset("""
    swift_bridgeObjectRetain swift_bridgeObjectRelease swift_bridgeObjectRetain_n swift_bridgeObjectRelease_n
    swift_retain swift_release swift_retain_n swift_release_n swift_retainCount
    swift_unknownObjectRetain swift_unknownObjectRelease swift_unknownObjectRetain_n swift_unknownObjectRelease_n
    swift_beginAccess swift_endAccess swift_allocObject swift_stdlib_random
    $s10Foundation4DataV15_RepresentationOys5UInt8VSicig
    $ss27_stringCompareWithSmolCheck__9expectingSbs11_StringGutsV_ADs01_G16ComparisonResultOtF
    $ss6HasherV5_seedABSi_tcfC $sSS4hash4intoys6HasherVz_tF $ss6HasherV9_finalizeSiyF
    $ss6HasherV8_combineyySuF $ss6HasherV8_combineyys5UInt8VF $ss6HasherV8_combineyys6UInt64VF
""".split())

# Explicit library exports only. Python's hypot uses a different algorithm.
CRT = frozenset('''acos acosh asin asinh atan atan2 atanh cbrt cos cosh exp exp2
                    fmod log log10 log2 pow sin sinh tan tanh copysign erf erfc
                    expm1 log1p sqrt'''.split())


class Entry(ct.Structure):
    _fields_ = [('function', P), ('calls', Q), ('kind', U), ('reg', I)]


MAX_DRAWS = 2048


class DrawRun(ct.Structure):
    _fields_ = [('prefix', Q * 7), ('last', Q), ('offsets', Q * MAX_DRAWS),
                ('used', U), ('limit', U), ('index', U), ('offset_reg', U),
                ('previous', Q), ('dense', Q)]


MAX_BINDINGS = 256
# Keep this order identical to the private enum in guest_gate.c.
COMPUTE_OPS = ('setBuffer:offset:atIndex:', 'setBufferOffset:atIndex:', 'setComputePipelineState:',
               'setTexture:atIndex:', 'setSamplerState:atIndex:', 'dispatchThreadgroups:threadsPerThreadgroup:',
               'dispatchThreads:threadsPerThreadgroup:',
               'dispatchThreadgroupsWithIndirectBuffer:indirectBufferOffset:threadsPerThreadgroup:',
               'memoryBarrierWithResources:count:', 'memoryBarrierWithScope:',
               'setBytes:length:atIndex:', 'setThreadgroupMemoryLength:atIndex:')
RENDER_OPS = ('setVertexBuffer:offset:atIndex:', 'setFragmentBuffer:offset:atIndex:',
              'setObjectBuffer:offset:atIndex:', 'setMeshBuffer:offset:atIndex:',
              'setVertexTexture:atIndex:', 'setFragmentTexture:atIndex:',
              'setVertexSamplerState:atIndex:', 'setFragmentSamplerState:atIndex:',
              'setObjectTexture:atIndex:', 'setMeshTexture:atIndex:',
              'setObjectSamplerState:atIndex:', 'setMeshSamplerState:atIndex:')
RASTER_OPS = ('setRenderPipelineState:', 'setDepthStencilState:', 'setTriangleFillMode:',
              'setCullMode:', 'setFrontFacingWinding:', 'setDepthClipMode:', 'setStencilReferenceValue:',
              'setStencilFrontReferenceValue:backReferenceValue:')
INDEXED_DRAW = ('drawIndexedPrimitives:indexCount:indexType:indexBuffer:indexBufferOffset:'
                'instanceCount:baseVertex:baseInstance:')
PAYLOAD_OPS = ('setVertexBytes:length:atIndex:', 'setFragmentBytes:length:atIndex:', INDEXED_DRAW)
INDIRECT_INDEXED = ('drawIndexedPrimitives:indexType:indexBuffer:indexBufferOffset:'
                    'indirectBuffer:indirectBufferOffset:')
RENDER_OFFSETS = ('setVertexBufferOffset:atIndex:', 'setFragmentBufferOffset:atIndex:')
RENDER_BUFFER_SLOTS = RENDER_OPS[:2] + RENDER_OFFSETS
PASS_OPS = ('setVisibilityResultMode:offset:', 'setViewport:', 'setScissorRect:')
FLOAT_OPS = ('setDepthBias:slopeScale:clamp:', 'setBlendColorRed:green:blue:alpha:')
DIRECT_DRAWS = tuple('drawPrimitives:vertexStart:vertexCount:'+suffix
                     for suffix in ('', 'instanceCount:', 'instanceCount:baseInstance:'))
RANGE_OPS = tuple('set' + stage + suffix
                  for suffix in ('Buffers:offsets:withRange:', 'Textures:withRange:', 'SamplerStates:withRange:')
                  for stage in ('Vertex', 'Fragment'))
ENCODER_OPS = (COMPUTE_OPS + RENDER_OPS + RASTER_OPS + PAYLOAD_OPS +
               RENDER_OFFSETS + (INDIRECT_INDEXED,) + PASS_OPS + RANGE_OPS + FLOAT_OPS + DIRECT_DRAWS)
ENCODER_EVENTS = tuple('msg.'+name for name in ENCODER_OPS)
RECENT_MESSAGES = tuple('msg '+name+' ' for name in ENCODER_OPS)
ENCODER_INDEX = {name: i for i, name in enumerate(ENCODER_OPS)}
BUFFER, OFFSET, PIPELINE, TEXTURE, SAMPLER, GROUPS, THREADS, INDIRECT, BARRIER, SCOPE = range(10)
COMPUTE_BYTES, THREADGROUP_MEMORY = range(10, 12)


@lru_cache(maxsize=256)
def _binding_layout(codes):
    """Cache only operation names and totals. Never cache a guest address or handle."""
    events = Counter(map(ENCODER_EVENTS.__getitem__, codes))
    selectors = tuple(map(ENCODER_OPS.__getitem__, codes))
    dispatches = codes.count(GROUPS) + codes.count(THREADS) + codes.count(INDIRECT)
    barriers = codes.count(BARRIER) + codes.count(SCOPE)
    return selectors, events, dispatches, barriers


@lru_cache(maxsize=256)
def _render_layout(codes):
    # Mixed row/message layouts recur across command buffers. Only cache
    # immutable names and counter deltas, never objects or guest storage.
    selectors, events, _, _ = _binding_layout(codes)
    indexed = events['msg.'+INDEXED_DRAW]
    inline_bytes = sum(events['msg.'+op] for op in PAYLOAD_OPS[:2])
    ranges = sum(events['msg.'+op] for op in RANGE_OPS)
    direct = sum(events['msg.'+op] for op in DIRECT_DRAWS)
    return selectors, events, indexed, inline_bytes, ranges, direct


class BindingRun(ct.Structure):
    _fields_ = [('receiver', Q), ('epoch', Q), ('selectors', Q * len(ENCODER_OPS)), ('buffers', Q * 62),
                ('codes', ct.c_ubyte * MAX_BINDINGS), ('tokens', Q * MAX_BINDINGS),
                ('used', U), ('limit', U), ('index', U),
                ('pipeline', U), ('valid_slots', U), ('render', U),
                ('device', Q), ('pending_count', Q), ('pending', Q * MAX_BINDINGS),
                ('records', ct.c_ubyte * (184 * MAX_BINDINGS)),
                ('message_count', U), ('byte_count', U), ('messages', ct.c_ubyte * MAX_BINDINGS),
                ('payload', Q * (16 * MAX_BINDINGS)), ('sources', P), ('visibility', Q), ('read', P), ('s0', I)]


ARC_SLOTS = 16384
ARC_PROBES = 4
RESOURCE_KINDS = {'MTLBuffer': BUFFER, 'MTLTexture': TEXTURE, 'MTLSamplerState': SAMPLER,
                  'MTLComputePipelineState': PIPELINE,
                  'MTLRenderPipelineState': ENCODER_INDEX[RASTER_OPS[0]],
                  'MTLDepthStencilState': ENCODER_INDEX[RASTER_OPS[1]],
                  # Reserved outside the encoder opcode range. Ownership only.
                  'MTLRenderCommandEncoder': 55, 'MTLComputeCommandEncoder': 56,
                  'MTLParallelRenderCommandEncoder': 57, 'MTLVertexDescriptor': 58,
                  'MTLCommandBuffer': 59, 'MTLFunctionDescriptor': 60, 'MTLCommandBufferDescriptor': 61,
                  'MTLHeap': 62, 'MTLSharedEvent': 63}
RESOURCE_METHODS = ('retain', 'release', 'buffer', 'parentTexture', 'heap', 'storageMode', 'size',
                    'contents', 'length', 'pixelFormat', 'width', 'height')
# Out-of-line host objects only. The final decrement still runs the normal
# lifetime code, including release of command and attachment dependencies.
ARC_OBJECTS = {
    'MTLRenderCommandEncoder': int, 'MTLComputeCommandEncoder': int, 'MTLBlitCommandEncoder': int,
    'MTLParallelRenderCommandEncoder': int, 'MTLVertexDescriptor': type(None),
    'MTLFunctionDescriptor': type(None), 'MTLCommandBufferDescriptor': type(None),
    'MTLCommandBuffer': dict, 'MTLRenderPassDescriptor': type(None),
    'MTLRenderPassColorAttachmentDescriptor': dict, 'MTLRenderPassColorAttachmentDescriptorArray': list,
    'MTLRenderPassDepthAttachmentDescriptor': dict, 'MTLRenderPassStencilAttachmentDescriptor': dict,
}
ARC_ONLY = 255


class _TextureLinks(ct.Structure):
    _fields_ = [('texture_buffer', Q), ('texture_parent', Q)]


class _BufferInfo(ct.Structure):
    _fields_ = [('guest_address', Q), ('guest_length', Q)]


class _ResourceInfo(ct.Union):
    _anonymous_ = ('texture', 'buffer')
    _fields_ = [('texture', _TextureLinks), ('buffer', _BufferInfo)]


class Owner(ct.Structure):
    _anonymous_ = ('info',)
    _fields_ = [('token', Q), ('refs', Q), ('binding_epoch', Q), ('length', Q), ('binding_kind', Q),
                ('device', Q), ('pending', Q), ('info', _ResourceInfo), ('storage_info', Q)]


class Ownership(ct.Structure):
    _fields_ = [('slots', Owner * ARC_SLOTS), ('retains', Q), ('releases', Q), ('stores', Q), ('autoreleased', Q),
                ('offered', Q), ('claimed', Q),
                ('heap', Q), ('heap_size', Q), ('stack', Q), ('stack_size', Q), ('load', P), ('store', P)]

    def bind(self, ptr, kind, data):
        # The allocator supplies a fresh token for each live object. Keep
        # the table stationary so references to existing slots stay valid.
        for i in range(ARC_PROBES):
            slot = self.slots[((ptr >> 4) + i) & (ARC_SLOTS-1)]
            if not slot.token:
                break
        else:
            return [kind, data, 1]
        slot.token, slot.refs, slot.binding_kind = ptr, 1, RESOURCE_KINDS.get(kind, ARC_ONLY)
        return NativeResource(kind, data, slot)


class NativeResource:
    """Share a count with the native bridge without exposing guest or host pointers."""
    __slots__ = ('kind', 'data', 'slot', 'detached', 'pass_slot')

    def __init__(self, kind, data, slot):
        self.kind, self.data, self.slot = kind, data, slot
        self.pass_slot = None

    def __getitem__(self, i):
        if i == 0:
            return self.kind
        if i == 1:
            return self.data
        if i == 2:
            return self.slot.refs if self.slot is not None else self.detached
        return (self.kind, self.data, self[2])[i]

    def __iter__(self):
        return iter((self.kind, self.data, self[2]))

    def __setitem__(self, i, value):
        if i == 1:
            if self.pass_slot is not None:
                self.drop_pass()
            if self.slot is not None:
                self.slot.texture_buffer = self.slot.texture_parent = self.slot.storage_info = 0
                self.slot.binding_epoch = self.slot.device = self.slot.length = 0
            self.data = value
            return
        require(i == 2, 'unexpected Metal object mutation')
        if self.slot is not None and not 0 < value < 1 << 64:
            self.detach()
        if self.slot is None:
            self.detached = value
        else:
            self.slot.refs = value

    def drop_pass(self):
        if self.pass_slot.token == self.slot.token:
            self.pass_slot.token = 0
        self.pass_slot = None

    def detach(self):
        # A previous borrowed command may still reference this Python
        # object when the native slot is reused for an unrelated resource.
        if self.slot is not None:
            if self.pass_slot is not None:
                self.drop_pass()
            self.detached = self.slot.refs
            self.slot.token = self.slot.refs = self.slot.binding_epoch = self.slot.length = 0
            self.slot.device = self.slot.pending = 0
            self.slot.texture_buffer = self.slot.texture_parent = self.slot.storage_info = 0
            self.slot = None


ATTACH_SETTERS = ('setLevel:', 'setSlice:', 'setLoadAction:', 'setStoreAction:', 'setClearStencil:')
ATTACH_FIELDS = ('level', 'slice', 'loadAction', 'storeAction', 'clearStencil')
ATTACH_LINKS = ('texture', 'resolveTexture', 'setTexture:', 'setResolveTexture:')
ATTACH_OPS = ATTACH_SETTERS + ATTACH_LINKS
ATTACH_KINDS = ('MTLRenderPassColorAttachmentDescriptor', 'MTLRenderPassDepthAttachmentDescriptor',
                'MTLRenderPassStencilAttachmentDescriptor')
ATTACH_SLOTS = 32
COLOR_QUERIES = ('sourceRGBBlendFactor', 'destinationRGBBlendFactor', 'rgbBlendOperation',
                 'sourceAlphaBlendFactor', 'destinationAlphaBlendFactor', 'alphaBlendOperation',
                 'writeMask', 'pixelFormat', 'blendingEnabled', 'isBlendingEnabled')
COLOR_CLASS = 'MTLRenderPipelineColorAttachmentDescriptor'


class AttachmentRun(ct.Structure):
    _fields_ = [('parent', Q), ('getter', Q), ('child', Q), ('selectors', Q * len(ATTACH_OPS)), ('links', Q * 2),
                ('values', Q * ATTACH_SLOTS), ('index', U), ('used', U), ('codes', ct.c_ubyte * ATTACH_SLOTS)]


VERTEX_GETTERS = ('attributes', 'layouts')
VERTEX_SET = ('setObject:atIndexedSubscript:',)


class VertexRun(ct.Structure):
    _fields_ = [('receiver', Q), ('arrays', Q * 2), ('getters', Q * 2), ('setter', Q),
                ('index', U), ('used', U), ('codes', ct.c_ubyte * 64)]


class TextureRun(ct.Structure):
    _fields_ = [('receiver', Q), ('selectors', Q * len(TEXTURE_QUERIES)),
                ('values', Q * len(TEXTURE_QUERIES)), ('index', U), ('used', U),
                ('codes', ct.c_ubyte * ATTACH_SLOTS)]


HOST_OPS = ('lock', 'unlock', 'tryLock', 'maxTotalThreadsPerThreadgroup', 'threadExecutionWidth')
# In a binding run the parent interleaves immutable resource getters
# using their existing method indices, after the five host operations.
INTERLEAVED_OPS = HOST_OPS + RESOURCE_METHODS
HOST_EVENTS = tuple('msg.' + op for op in INTERLEAVED_OPS)


class HostSends(ct.Structure):
    _fields_ = [('receiver', Q), ('selectors', Q * len(HOST_OPS)), ('guard', P),
                ('locks', Q), ('queries', Q), ('used', U), ('codes', ct.c_ubyte * MAX_BINDINGS),
                ('positions', ct.c_uint16 * MAX_BINDINGS), ('receivers', Q * MAX_BINDINGS)]


POOL_ROWS = 128
PASS_KINDS = ('MTLRenderPassDescriptor', ATTACH_KINDS[0] + 'Array', *ATTACH_KINDS)
PASS_GETTERS = ('colorAttachments', 'depthAttachment', 'stencilAttachment')
PASS_DIMENSIONS = ('renderTargetWidth', 'renderTargetHeight', 'renderTargetArrayLength', 'defaultRasterSampleCount')
PASS_SETTERS = tuple('set'+key[0].upper()+key[1:]+':' for key in PASS_DIMENSIONS) + ('setVisibilityResultBuffer:',)
ATTACHMENT_OPS = (*PASS_GETTERS, 'objectAtIndexedSubscript:', *ATTACH_OPS, 'loadAction', 'storeAction', *PASS_SETTERS)
PASS_NAMES = (PASS_GETTERS + PASS_SETTERS, ATTACHMENT_OPS[3:4], *(ATTACHMENT_OPS[4:15],)*3)
PASS_SLOTS, PASS_LOG = 1024, 128


class PassSlot(ct.Structure):
    _fields_ = [('token', Q), ('kind', Q), ('fields', Q * 8), ('lane', Q)]


class PassTable(ct.Structure):
    _fields_ = [('selectors', Q * len(ATTACHMENT_OPS)), ('slots', PassSlot * PASS_SLOTS)]


class PassRun(ct.Structure):
    _fields_ = [('table', ct.POINTER(PassTable)), ('tokens', Q * PASS_LOG),
                ('values', Q * PASS_LOG), ('ops', ct.c_ubyte * PASS_LOG), ('used', U)]


LOG_PLACEMENT, LOG_PASS, LOG_EMPTY_POOL = 0x200, 0x400, 0x800
LOG_RENDER, LOG_DESCRIPTOR, LOG_RESOURCE, LOG_HEAP = 0x1000, 0x2000, 0x4000, 0x8000
COMMAND_CLASS = 'MTLCommandBufferDescriptor'
COMMAND_OPS = ('alloc', 'init', 'setRetainedReferences:', 'setErrorOptions:')
POOL_ALLOC, POOL_INIT, POOL_RELEASE, POOL_PUSH, POOL_POP = range(1, 6)


class PlacementBudget(ct.Structure):
    _fields_ = [('selector', Q), ('maximum', Q), ('page', Q), ('bytes', Q), ('handles', Q)]


class PlacementRun(ct.Structure):
    _fields_ = [('budget', ct.POINTER(PlacementBudget)), ('used', Q), ('rows', (Q*5)*16)]


class PoolRun(ct.Structure):
    _fields_ = [(name, Q) for name in ('receiver', 'alloc', 'init', 'release', 'messages', 'functions')]
    _fields_ += [('count', U), ('active', U), ('objects', Q * POOL_ROWS),
                 ('tokens', Q * POOL_ROWS), ('stages', ct.c_ubyte * POOL_ROWS),
                 ('stack', ct.c_ubyte * POOL_ROWS), ('order', ct.c_uint16 * (POOL_ROWS * 3)),
                 ('used', U), ('cursor', P), ('end', Q), ('limit', Q),
                 ('command_class', Q), ('command_ops', Q*4), ('descriptor', Q),
                 ('retained', Q), ('errors', Q), ('initialized', U), ('sends', U),
                 ('render', ct.POINTER(BindingRun)), ('outer', Q), ('closed', Q),
                 ('passes', ct.POINTER(PassRun)), ('placements', ct.POINTER(PlacementRun))]


HEAP_QUERY = 'heapBufferSizeAndAlignWithLength:options:'
PLACE_BUFFER = 'newBufferWithLength:options:offset:'


class ResourceMethods(ct.Structure):
    _fields_ = [('slots', ct.POINTER(Owner)), ('selectors', Q*len(RESOURCE_METHODS)), ('masks', Q*2)]


class HeapQueries(ct.Structure):
    _fields_ = [('receiver', Q), ('selector', Q), ('rows', (Q*4)*4096)]

    def row(self, length, options):
        mix = (length ^ (options << 32)) * 0x9e3779b97f4a7c15
        return self.rows[(mix >> 52) & 4095]


class Gate(ct.Structure):
    _fields_ = [('read', P), ('write', P), ('fallback', P), ('unary', P),
                ('entries', ct.POINTER(Entry)), ('gate', Q), ('result', Q),
                ('count', U), ('pc', I), ('x0', I), ('enabled', I),
                ('batch', P), ('service', P), ('args', Q * 8), ('write_result', I),
                ('draws', ct.POINTER(DrawRun)), ('inline_calls', Q), ('ownership', ct.POINTER(Ownership)),
                ('bindings', ct.POINTER(BindingRun)), ('arena', P), ('arc_return', ct.POINTER(Q)),
                ('inline_stores', Q), ('inline_dispatches', Q), ('inline_barriers', Q),
                ('attachment', ct.POINTER(AttachmentRun)), ('tlv', ct.POINTER(Q)), ('inline_tlv', Q),
                ('cosine', P), ('inline_math', Q), ('mutex_slots', ct.POINTER(Q)),
                ('unfair_slots', ct.POINTER(Q)), ('thread', Q), ('lock_calls', Q), ('unfair_calls', Q), ('pending', Q),
                ('inline_realloc', Q), ('inline_calloc', Q), ('texture', ct.POINTER(TextureRun)),
                ('tsd', Q), ('tsd_keys', ct.POINTER(ct.c_ubyte)), ('tsd_calls', Q),
                ('file_data', ct.c_char_p), ('file_token', Q), ('file_calls', Q), ('file_bytes', Q),
                ('file_size', U), ('file_used', U), ('rw_slots', ct.POINTER(Q)),
                ('pthread', Q), ('rw_calls', Q), ('identity_calls', Q), ('nil_messages', Q),
                ('vector_calls', Q), ('host', ct.POINTER(HostSends)), ('pools', ct.POINTER(PoolRun)),
                ('heap', ct.POINTER(HeapQueries)), ('heap_hits', Q),
                ('waiting_conditions', ct.POINTER(Q)), ('wake_group', P), ('byrefs', ct.POINTER(Q)),
                ('resources', ct.POINTER(ResourceMethods)), ('resource_count', Q), ('resource_sends', Q*32), ('joined_readers', Q),
                ('interrupts', Q), ('vertex', ct.POINTER(VertexRun))]


# Only commands that manipulate host-side state or record commands. A new
# mapping (including a first contents access), a protected write and a
# nested entry have their own mandatory native drain in the engine.
_WINDOW_MESSAGES = frozenset((*ENCODER_OPS, *ATTACHMENT_OPS, *RESOURCE_METHODS, HEAP_QUERY,
                              'newBufferWithLength:options:offset:', 'renderCommandEncoderWithDescriptor:',
                              'parallelRenderCommandEncoderWithDescriptor:', 'renderCommandEncoder',
                              'computeCommandEncoderWithDescriptor:', 'computeCommandEncoder',
                              'setColorStoreAction:atIndex:', 'setDepthStoreAction:', 'setStencilStoreAction:',
                              'setClearColor:', 'setClearDepth:', 'setDepthAttachment:', 'setStencilAttachment:',
                              'sampleCount', 'bufferBytesPerRow', 'bufferOffset', 'endEncoding', 'init'))


class NativeGate:
    window = None

    def __init__(self, vm, base):
        require(vm.timed_slices and vm.scalar_math and u.__version__ == '2.1.4'
                and ct.sizeof(P) == 8 and ct.sizeof(DrawRun) == 16480
                and ct.sizeof(HostSends) == 2896 and ct.sizeof(Gate) == 808 and ct.sizeof(PoolRun) == 3272
                and ct.sizeof(PlacementBudget) == 40 and ct.sizeof(PlacementRun) == 656
                and ct.sizeof(PassSlot) == 88 and ct.sizeof(PassRun) == 2192 and ct.sizeof(PassTable) == 90272
                and ct.sizeof(Entry) == 24 and ct.sizeof(Ownership) == 1310816 and ct.sizeof(HeapQueries) == 131088
                and ct.sizeof(ResourceMethods) == 120
                and ct.sizeof(AttachmentRun) == 408 and ct.sizeof(TextureRun) == 208 and ct.sizeof(VertexRun) == 120
                and ct.sizeof(BindingRun) == 85488,
                'native import ABI mismatch')
        self.vm = vm
        self.dll = ct.CDLL(str(build(Path(__file__).with_name('guest_gate.c'))))
        from native_arena import install
        self.arena = install(vm, self.dll)
        self.crt = ct.CDLL('ucrtbase.dll')
        self.math_calls = self.unary_calls = self.objc_calls = self.swift_calls = 0
        self.pattern_calls = self.clock_calls = self.nil_messages = self.format_calls = self.unsafe_claims = 0
        self.indexed_draws = self.inline_bytes = self.range_calls = self.range_records = 0
        self.render_calls = self.render_bindings = self.render_states = self.nil_arc_calls = 0
        self.ownership = Ownership() if getattr(vm.extension, 'native_resource_refs', False) else None
        self.collected_arc = (0, 0, 0, 0, 0, 0)
        self._return_cell = None
        self.draw_context = self.message_index = None
        self.draws = DrawRun()
        self.bindings = BindingRun(read=ct.cast(uclib.uc_reg_read, P), s0=S0)
        self.direct_draws = self.float_sends = 0
        self.attachment = AttachmentRun()
        self.attachment_calls = 0
        self.attachment_context = None
        self.attachment_selectors = None
        self.attachment_names = -1
        self.host_methods = {}
        self.vertex = VertexRun()
        self.vertex_context = None
        self.vertex_names, self.vertex_calls = -1, 0
        self.texture = TextureRun()
        self.texture_calls = self.texture_names = self.color_queries = 0
        self.query_ops = TEXTURE_QUERIES
        self.color_names, self.color_selectors = -1, ()
        self.binding_context = self.slot_owner = None
        self.reused_bindings = self.compute_bytes = self.threadgroup_lengths = 0
        self.binding_epoch = self.binding_calls = self.dispatch_calls = self.barrier_calls = 0
        self.services = {}
        self.handlers = {}
        self.slots = []
        from runtime import Darwin
        bulk = (self.ownership is not None and vm.frameworks and
                getattr(vm, 'allocation_limit', 0) >= 1 << 20 and
                vm.service == Darwin.service.__get__(vm) and vm.copy_memory == Darwin.copy_memory.__get__(vm))
        count = len(vm.imports)
        table = (Entry * count)()
        for address, symbol in vm.imports.items():
            index, rest = divmod(address - base, 8)
            require(not rest and 0 <= index < count, 'non-contiguous import stubs')
            name = symbol[1:]
            if self.ownership is not None and name == 'objc_storeStrong' and name in vm.extension.functions:
                table[index].kind = STORE
                continue
            if name in LOCK_OPS and self.ownership is not None:
                table[index].kind, table[index].reg = LOCK_OPS[name]
            elif (name in ('mach_absolute_time', 'mach_continuous_time', 'clock_gettime_nsec_np',
                           'clock_gettime', 'gettimeofday') and self.ownership is not None
                  and (name in vm.extension.functions) == (name != 'gettimeofday')):
                import clocks
                kind = {'clock_gettime_nsec_np': NSEC_TIME, 'clock_gettime': TIME_SPEC,
                        'gettimeofday': WALL_TIME}.get(name, UPTIME)
                scale = clocks.counter_scale()
                if (not scale or (kind != UPTIME and clocks.realtime_ns is not clocks.windows_utc)
                        or (kind in (TIME_SPEC, WALL_TIME) and not hasattr(uclib, 'congeal_import_short_write_v1'))):
                    continue
                table[index].kind, table[index].reg = kind, scale
            elif (name == 'objc_unsafeClaimAutoreleasedReturnValue' and self.ownership is not None
                  and name in vm.extension.functions):
                table[index].kind = ARC_UNSAFE_CLAIM
            elif bulk and name in ('memcpy', 'memmove', 'memset', 'bzero') and name not in vm.extension.functions:
                table[index].kind = BULK_MEMORY
                table[index].reg = 2 if name == 'bzero' else int(name == 'memset')
            elif (name == 'memset_pattern16' and self.ownership is not None and vm.frameworks
                  and name not in vm.extension.functions and hasattr(uclib, 'congeal_import_vector_v1')
                  and hasattr(uclib, 'congeal_import_short_write_v1')):
                table[index].kind = PATTERN16
                table[index].reg = int(hasattr(uclib, 'congeal_import_pattern_v1'))
            elif (name in VECTOR_OPS and self.ownership is not None and name in vm.extension.functions
                  and hasattr(uclib, 'congeal_import_vector_v1')):
                table[index].kind = VECTOR
                table[index].reg = VECTOR_OPS[name]
            elif (name == 'snprintf' and self.ownership is not None and name in vm.extension.functions
                  and hasattr(uclib, 'congeal_import_cstring_v1')):
                table[index].kind = SHORT_FORMAT
            elif name == 'fread' and self.ownership is not None:
                table[index].kind = FREAD
            elif name == '_tlv_bootstrap' and self.ownership is not None:
                table[index].kind = TLV
            elif name in ('pthread_getspecific', 'pthread_setspecific') and self.ownership is not None:
                table[index].kind = TSD
                table[index].reg = int(name == 'pthread_setspecific')
            elif self.arena and self.ownership is not None and name in ('realloc', 'calloc'):
                table[index].kind = RESIZE if name == 'realloc' else ZEROED
            elif name in vm.unary_imports:
                table[index].kind = UNARY
                handler = self.handlers[index] = vm.unary_imports[name]
                if self.arena:
                    from guest_exec import GuestProcess
                    system = vm.extension
                    ordinary = {'malloc': GuestProcess._malloc, '_Znwm': GuestProcess._new,
                                '_Znam': GuestProcess._new, 'free': GuestProcess._free,
                                '_ZdlPv': GuestProcess._free, '_ZdaPv': GuestProcess._free}
                    if name in ordinary and handler == ordinary[name].__get__(system):
                        table[index].reg = -1 if ordinary[name] is GuestProcess._free else 1
            elif name in HASH_ARITY and name not in vm.extension.functions:
                # Let the regular Swift ABI load its own runtime on first use.
                table[index].kind = SERVICE
                self.services[index] = name, True
            elif (name in OBJC_CALLS or name in SWIFT_CALLS) and name not in vm.extension.functions:
                self.services[index] = name, name in SWIFT_CALLS
                if name in ('objc_retain', 'objc_release', 'objc_retainAutoreleasedReturnValue'):
                    # Ordinary retains and matching return claims are distinct
                    # operations. The latter must leave the count unchanged.
                    table[index].kind = NIL_ARC
                    table[index].reg = {'objc_retain': 1, 'objc_release': -1,
                                        'objc_retainAutoreleasedReturnValue': 2}[name]
                else:
                    table[index].kind = SERVICE
                    if name == 'objc_msgSend' and vm.frameworks:
                        table[index].reg = 1
                    elif name == 'objc_autoreleasePoolPush':
                        table[index].reg = 2
                    elif name == 'objc_autoreleasePoolPop':
                        table[index].reg = 3
                    if self.ownership is not None and name == 'objc_autoreleaseReturnValue':
                        table[index].kind = ARC_OFFER
                    continue  # The checked service counts every slow call.
            elif (name in ('ldexp', 'ldexpf', '__sincos_stret', '__sincosf_stret')
                  and name not in vm.extension.functions):
                # This mixed ABI is only enabled by the optional lane callback.
                # All misses keep the existing Python service path.
                single = name in ('ldexpf', '__sincosf_stret')
                scale = name.startswith('ldexp')
                ptr = ct.cast(self.crt.ldexp if scale else self.crt.sin, P)
                table[index] = Entry(ptr, 0, (LDEXP if scale else SINCOS) | int(single), S0 if single else D0)
            elif name in vm.scalar_math.calls:
                single, binary = parameters(name)
                stem = name[:-1] if single else name
                if stem not in CRT:
                    continue
                ptr = ct.cast(getattr(self.crt, stem), P)
                table[index] = Entry(ptr, 0, MATH | int(single) | (BINARY if binary else 0),
                                     S0 if single else D0)
            else:
                continue
            self.slots.append((name, table[index]))

        # Keep the same exception propagation as Unicorn's hook_add wrapper.
        # ctypes never passes a guest-provided pointer to either callback.
        self.fallback = uccallback(vm.uc, ct.CFUNCTYPE(None, P, U))(self._fallback)
        self.unary = uccallback(vm.uc, ct.CFUNCTYPE(None, P, U, Q))(self._unary)
        self.service = uccallback(vm.uc, ct.CFUNCTYPE(None, P, U))(self._service)
        self.state = Gate(ct.cast(uclib.uc_reg_read, P), ct.cast(uclib.uc_reg_write, P),
                          ct.cast(self.fallback, P), ct.cast(self.unary, P), table, base, 0,
                          count, PC, X0, 0, ct.cast(uclib.uc_reg_read_batch, P), ct.cast(self.service, P))
        self.interrupt_count = ct.addressof(self.state) + Gate.interrupts.offset
        self._lock_tables = self.lock_cell = None
        self.host = HostSends()
        self.pools = PoolRun()
        self.parent_pool_closes = self.render_pool_sends = 0
        self.passes, self.pass_table = PassRun(), None
        self.pass_calls, self.pass_names = 0, -1
        self.pool_owners = {}
        self.command_template = None
        self.heap_queries = None
        self.placement_selector = 0
        self.heap_hits = self.bulk_calls = self.resource_calls = self.texture_links = self.storage_queries = 0
        self.interleaved_queries = 0
        self.resource_methods = None
        self.state.cosine = ct.cast(self.crt.cos, P)
        self.state.draws = ct.pointer(self.draws)
        if self.arena:
            self.state.arena = self.arena.ptr
        if self.ownership is not None:
            from runtime import HEAP
            self.ownership.heap = HEAP
            self.ownership.load = ct.cast(uclib.uc_mem_read, P)
            self.ownership.store = ct.cast(uclib.uc_mem_write, P)
            self.state.ownership = ct.pointer(self.ownership)
            self.state.bindings = ct.pointer(self.bindings)
            self.state.attachment = ct.pointer(self.attachment)
            self.state.texture = ct.pointer(self.texture)
            self.state.vertex = ct.pointer(self.vertex)
            self.state.host = ct.pointer(self.host)
            if self.arena and vm.frameworks:
                if (vm.service == Darwin.service.__get__(vm) and vm.dispatch == Darwin.dispatch.__get__(vm)
                        and vm.obj == Darwin.obj.__get__(vm) and vm.ref == Darwin.ref.__get__(vm)):
                    self.state.pools = ct.pointer(self.pools)
        hook = ct.c_size_t()
        err = uclib.uc_hook_add(vm.uc._uch, ct.byref(hook), u.UC_HOOK_INTR,
                               ct.cast(self.dll.import_trap, P), ct.byref(self.state), 1, 0)
        if err:
            raise u.UcError(err)
        vm.uc._congeal_gate = self
        self.inline = False
        register = getattr(uclib, 'congeal_imports_v1', None)
        if register:
            register.argtypes = [P, ct.c_size_t, Q, U, P]
            register.restype = I
            self.inline = bool(register(vm.uc._uch, hook, base, count, ct.cast(self.dll.try_import, P)))

        self.inline_data = False
        data = getattr(uclib, 'congeal_import_data_v1', None)
        if self.inline and self.ownership is not None and data:
            data.argtypes = [P, ct.c_size_t, P]
            data.restype = I
            self.inline_data = bool(data(vm.uc._uch, hook, ct.cast(self.dll.try_data, P)))

        self.short_writes = self.inline_data and hasattr(uclib, 'congeal_import_short_write_v1')
        self.inline_fp = False
        floating = getattr(uclib, 'congeal_import_fp_v1', None)
        if self.inline and floating:
            floating.argtypes = [P, ct.c_size_t, P]
            floating.restype = I
            self.inline_fp = bool(floating(vm.uc._uch, hook, ct.cast(self.dll.try_fp, P)))

        # Older engines simply try each registered predicate in order.
        # This array is owned by the gate for the full hook lifetime.
        self.routes = None
        route = getattr(uclib, 'congeal_import_routes_v1', None)
        if self.inline and route:
            routes = (ct.c_uint8 * count)(*(self._route(entry.kind) for entry in table))
            route.argtypes = [P, ct.c_size_t, P, U]
            route.restype = I
            if route(vm.uc._uch, hook, routes, count):
                self.routes = routes

    def _route(self, kind):
        """Select predicates, never implementations. Misses keep the ordinary trap."""
        if kind == SERVICE:
            return 3 if self.inline_data else 1
        if kind in (STORE, TLV, UNFAIR, RESIZE, ZEROED, TSD, FREAD, VECTOR, PATTERN16, BULK_MEMORY, SHORT_FORMAT, WALL_TIME, TIME_SPEC):
            return 2 if self.inline_data else 0
        if kind & (MATH | LDEXP | SINCOS):
            return 4 if self.inline_fp else 0
        if kind in (NIL_ARC, ARC_OFFER, UNARY, MUTEX, UPTIME, NSEC_TIME, RW_LOCK, THREAD_IDENTITY, ARC_UNSAFE_CLAIM):
            return 1
        return 0

    def invalidate_host_sends(self):
        # Dynamic class registration may introduce a guest implementation
        # for an out-of-line resource. A new checked send must resolve it.
        self.host_methods.clear()
        if self.pass_table is not None:
            ct.memset(ct.byref(self.pass_table), 0, ct.sizeof(PassTable))
            self.pass_names = -1
        self.command_template = None
        self.host.selectors[:] = (0,) * len(HOST_OPS)
        self.forget_device()
        self.placement_selector = 0
        self.state.resources = self.resource_methods = None
        self.pools.receiver = self.pools.alloc = self.pools.init = self.pools.release = 0
        self.host.receiver = self.host.guard = 0
        self.lock_cell = None

    def publish_texture_links(self, ptr, buffer, parent):
        """Only the actual texture constructor knows when its backing is held."""
        if not self.state.pools:
            return
        obj = self.vm.objects.get(ptr)
        if (type(obj) is not NativeResource or obj.kind != 'MTLTexture' or obj.slot is None
                or buffer & 1 or obj.slot.token != ptr or type(obj.data) is not dict
                or obj.data.get('buffer', 0) != buffer or obj.data.get('parentTexture', 0) != parent):
            return
        obj.slot.texture_buffer = buffer | 1
        obj.slot.texture_parent = parent
        # MetalABI has both the native handle and a strong device reference.
        # Do not make a worker stop on the first binding of each new image.
        device = obj.data.get('device')
        if type(device) is int and 0 < device < 1 << 64:
            obj.slot.device = device
        pixel, width, height = (obj.data.get(k) for k in RESOURCE_METHODS[9:])
        if all(type(n) is int and 0 < n < 1 << 20 for n in (pixel, width, height)):
            obj.slot.storage_info = pixel | width << 20 | height << 40

    def publish_storage(self, ptr, heap=0):
        """Called only after MetalABI has acquired the backing references."""
        obj = self.vm.objects.get(ptr)
        if (not self.state.pools or type(obj) is not NativeResource or obj.slot is None
                or obj.slot.token != ptr or type(obj.data) is not dict):
            return
        if obj.kind == 'MTLHeap':
            size = obj.data.get('size')
            if type(size) is int and 0 < size < 1 << 64:
                obj.slot.storage_info = size
                if obj.data.get('type') == 1 and obj.data.get('storageMode') in (0, 2):
                    # Only explicitly placed heaps have a stable offset.
                    # Zero denotes an unpublished or automatic heap.
                    obj.slot.device = obj.data['device']
                    obj.slot.length = 1 + (obj.data['storageMode'] << 4) + obj.data['cpuCacheMode']
        elif obj.kind == 'MTLBuffer' and not heap & 15 and obj.data.get('heap', 0) == heap:
            mode = obj.data.get('storageMode')
            if type(mode) is int and 0 <= mode <= 2:
                # 16-byte aligned guest token. A zero word means unpublished.
                obj.slot.storage_info = heap | (mode + 1)
                length = obj.data.get('length')
                if type(length) is int and 0 < length < 1 << 64:
                    obj.slot.guest_length = length
                    device = obj.data.get('device')
                    if type(device) is int and 0 < device < 1 << 64:
                        # Only a checked constructor calls publish_storage.
                        # Never substitute the page-rounded allocation size.
                        obj.slot.length = length
                        obj.slot.device = device

    def _builtin_methods(self, kind, names):
        registry = self.vm.objc
        cls = registry.classes.get(kind)
        if not cls:
            return True
        key = cls, names
        if key not in self.host_methods:
            # A category or superclass may override just one of these
            # methods. Class registration and additions clear this cache.
            self.host_methods[key] = (cls in registry.records and registry.records[cls].name == kind
                                      and all(c.is_host and not c.is_meta and c.methods.keys().isdisjoint(names)
                                              for c in registry.hierarchy(cls)))
        return self.host_methods[key]

    def capture_resource_method(self, ptr, op, obj):
        vm, a = self.vm, self.state.args
        if (self.message_index is None or not self.state.pools or not ptr or ptr & 15
                or a[0] != ptr or not a[1] or not vm.objc.registered or vm.pending_graphics
                or vm.callbacks.deallocators or vm.objc._selector_names.get(a[1]) != op
                or obj.slot is None or obj.kind not in RESOURCE_KINDS
                or not self._builtin_methods(obj.kind, (op,))):
            return
        methods = self.resource_methods
        if methods is None:
            self.resource_methods = methods = ResourceMethods(self.ownership.slots)
            self.state.resources = ct.pointer(methods)
        index = RESOURCE_METHODS.index(op)
        if methods.selectors[index] in (0, a[1]):
            methods.selectors[index] = a[1]
            if index < 2:
                methods.masks[index] |= 1 << RESOURCE_KINDS[obj.kind]

    def publish_resource_sends(self, state, *, ordered=False):
        count = state.resource_count
        sends = state.resource_sends[:count]
        state.resource_count = 0
        self.objc_calls += count
        self.state.inline_calls += count
        vm = self.vm
        vm.events['objc_msgSend'] += count
        links = queries = textures = 0
        for token in sends:
            index = token & 15
            op = RESOURCE_METHODS[index]
            links += 2 <= index < 4
            queries += 4 <= index < 9
            textures += index >= 9
            vm.events['msg.'+op] += 1
            if not ordered:
                vm.last_selectors.append(op)
                vm.recent.append('msg '+op+' '+hex(token & ~15))
        self.resource_calls += count - links - queries - textures
        self.texture_links += links
        self.storage_queries += queries
        self.texture_calls += textures
        return links, queries, textures

    def forget_device(self, ptr=None):
        if self.heap_queries is not None and (ptr is None or self.heap_queries.receiver == ptr):
            self.state.heap = self.heap_queries = None

    def capture_heap_query(self, ptr, length, options, size, alignment):
        """Remember a completed normal send with immutable selector and device."""
        vm, a = self.vm, self.state.args
        if (self.message_index is None or not self.state.pools or not alignment
                or not ptr or ptr != a[0] or not a[1] or length != a[2] or options != a[3]
                or vm.pending_graphics or vm.callbacks.deallocators or not vm.objc.registered
                or vm.objc._selector_names.get(a[1]) != HEAP_QUERY or ptr in vm.objc.records
                or ptr in vm.swift or ptr in vm.abi.immortal or vm.objc.resolve(ptr, HEAP_QUERY)):
            return
        h = self.heap_queries
        if h is None or h.receiver != ptr or h.selector != a[1]:
            self.heap_queries = h = HeapQueries(ptr, a[1])
            self.state.heap = ct.pointer(h)
        h.row(length, options)[:] = length, options, size, alignment

    def capture_placement(self, heap):
        vm, a = self.vm, self.state.args
        if (self.placement_selector or self.message_index is None or not self.state.pools
                or a[0] != heap or not a[1] or vm.pending_graphics or vm.callbacks.deallocators
                or not vm.objc.registered or heap in vm.objc.records or heap in vm.swift
                or vm.objc._selector_names.get(a[1]) != PLACE_BUFFER
                or not self._builtin_methods('MTLHeap', (PLACE_BUFFER,))):
            return
        obj = vm.objects.get(heap)
        if type(obj) is NativeResource and obj.slot is not None and obj.slot.length:
            self.placement_selector = a[1]
            if self.resource_methods is None:
                self.resource_methods = ResourceMethods(self.ownership.slots)
                self.state.resources = ct.pointer(self.resource_methods)

    def placement_budget(self):
        if (not self.placement_selector or self.heap_queries is None or not self.state.pools
                or self.vm.pending_graphics or self.vm.callbacks.deallocators):
            return
        from metal_abi import MetalABI
        m = self.vm.metal_abi
        if type(m) is not MetalABI or m.vm is not self.vm:
            return
        page, handles = m.page_size, m.buffer_handle_limit - len(m.buffers)
        available = m.buffer_limit - m.buffer_bytes
        if (0 < page <= 65536 and not page & (page-1) and page <= available < 1 << 63
                and 0 < handles < 1 << 63 and 0 < m.max_buffer <= 1 << 40):
            return PlacementBudget(self.placement_selector, m.max_buffer, page, available, handles)

    def publish_placements(self, run):
        vm = self.vm
        for i in range(run.used):
            token, heap, n, options, offset = run.rows[i]
            desc = vm.handle(heap, 'MTLHeap')
            ptr = vm.metal_abi._place(heap, desc, PLACE_BUFFER, (n, options, offset), reserved=token)
            require(ptr == token, 'inconsistent worker heap placement')
        vm.events['objc_msgSend'] += run.used
        vm.events['msg.'+PLACE_BUFFER] += run.used
        self.objc_calls += run.used
        self.state.inline_calls += run.used

    def placement_requirements(self, device, length, options):
        # Exactly the result returned to this guest. A shared result is
        # already page rounded. Placement validates its offset and bounds.
        h = self.heap_queries
        if h is not None and h.receiver == device and not self.vm.pending_graphics:
            n, flags, size, align = h.row(length, options)
            if n == length and flags == options and size >= n and align and not align & (align-1):
                return size, align

    def publish_heap_queries(self, count, *, ordered=False):
        vm = self.vm
        self.heap_hits += count
        self.objc_calls += count
        self.state.inline_calls += count
        vm.events['objc_msgSend'] += count
        vm.events['msg.'+HEAP_QUERY] += count
        if ordered:
            return
        receiver = self.heap_queries.receiver
        n = min(count, max(vm.last_selectors.maxlen, vm.recent.maxlen))
        vm.last_selectors.extend([HEAP_QUERY]*n)
        vm.recent.extend(['msg '+HEAP_QUERY+' '+hex(receiver)]*n)

    def forget_lock(self, ptr):
        if ptr == self.host.receiver:
            self.host.receiver = self.host.guard = 0
            self.lock_cell = None

    def forget(self, ptr):
        self.forget_lock(ptr)
        obj = self.vm.objects.get(ptr)
        if type(obj) is NativeResource:
            obj.detach()

    def object(self, ptr, kind, data):
        if (self.ownership is not None and ptr and
                ((kind in RESOURCE_KINDS and kind not in ARC_OBJECTS and isinstance(data, dict))
                     or ARC_OBJECTS.get(kind) is type(data) or (data is None and kind in ATTACH_KINDS))
                and ptr not in self.vm.swift and ptr not in self.vm.abi.immortal
                and ptr not in self.vm.objc.records):
            return self.ownership.bind(ptr, kind, data)
        return [kind, data, 1]

    def ownership_counts(self):
        state = self.ownership
        return (state.retains, state.releases, state.stores) if state is not None else (0, 0, 0)

    def all_arc_counts(self):
        s = self.ownership
        return ((s.retains, s.releases, s.stores, s.autoreleased, s.offered, s.claimed)
                if s is not None else (0, 0, 0, 0, 0, 0))

    def _capture_pool(self, receiver, selector, result):
        """Learn only stable selectors that have used the built-in implementation."""
        vm, run = self.vm, self.pools
        objc = vm.objc
        if not result or not getattr(objc, 'registered', False) or not selector:
            return
        op = objc._selector_names.get(selector)
        if op != 'alloc' or result not in vm.objects:
            return
        ob = vm.objects[result]
        if type(ob) is not list or ob != ['NSAutoreleasePool', None, 1]:
            return
        cls = objc.records.get(receiver)
        if (not cls or not cls.is_host or cls.is_meta or cls.name != 'NSAutoreleasePool'
                or receiver != objc.cls(cls.name) or objc.resolve(receiver, 'alloc')
                or vm.sizes.get(result) != 32 or not vm.frameworks):
            return
        run.receiver, run.alloc = receiver, selector
        for name in ('init', 'release'):
            address = objc.selectors.get(name)
            if (address and objc._selector_names.get(address) == name
                    and not objc.lookup(receiver, name)):
                setattr(run, name, address)

    def capture_command_class(self, receiver, ptr):
        """Learn an exact, checked +alloc. Only host instances with no ivars."""
        if (self.command_template or self.message_index is None or not self.state.pools
                or self.state.args[0] != receiver or not self.inline_data):
            return
        vm, registry = self.vm, self.vm.objc
        cls = registry.records.get(receiver)
        if (not registry.registered or not cls or not cls.is_host or cls.is_meta
                or cls.name != COMMAND_CLASS or cls.instance_size != 8 or vm.sizes.get(ptr) != 16
                or registry.classes.get(COMMAND_CLASS) != receiver or registry.resolve(receiver, 'alloc')
                or not self._builtin_methods(COMMAND_CLASS, COMMAND_OPS[1:])):
            return
        names = registry._selector_names
        ops = [registry.selectors.get(name, 0) for name in COMMAND_OPS]
        ops = tuple(p if names.get(p) == name else 0 for p, name in zip(ops, COMMAND_OPS))
        if ops[0] and ops[1] and self.state.args[1] == ops[0]:
            self.command_template = receiver, ops

    def publish_command(self, run):
        vm, ptr = self.vm, run.descriptor
        require(ptr and not ptr & 15 and ptr not in vm.objects, 'bad worker descriptor reservation')
        vm.sizes[ptr] = 16
        data = (dict(retainedReferences=run.retained, errorOptions=run.errors)
                if run.initialized else None)
        ob = vm.objects[ptr] = self.object(ptr, COMMAND_CLASS, None)
        if data is not None:
            ob[1] = data
        vm.events['objc_msgSend'] += run.sends
        for code in run.order[:run.used]:
            if code & LOG_DESCRIPTOR:
                vm.events['msg.'+COMMAND_OPS[code & 3]] += 1
        self.objc_calls += run.sends
        self.state.inline_calls += run.sends

    def empty_pool(self, stack):
        """Only an ordinary, unobserved object at the pthread's empty top."""
        if not stack or stack[-1][1] or not self.pools.release:
            return 0
        token = stack[-1][0]
        ptr = self.pool_owners.get(token)
        if not ptr:
            return 0
        vm = self.vm
        obj = vm.objects.get(ptr)
        if (type(obj) is not list or obj != ['NSAutoreleasePool', token, 1]
                or self.pools.receiver != vm.objc.classes.get('NSAutoreleasePool')
                or vm.objc._selector_names.get(self.pools.release) != 'release'
                or ptr in vm.objc.weak_targets or ptr in vm.objc.owned_arrays or ptr in vm.metal_labels
                or ptr in vm.objc.records or ptr in vm.swift or ptr in vm.abi.immortal
                or vm.callbacks.deallocators):
            return 0
        return ptr

    def _flush_pools(self):
        """Publish reservations before a service, a context switch or an error."""
        self.parent_pool_closes += self.pools.closed
        self.publish_pools(self.pools, self.vm.pools, self.state)

    def publish_pools(self, run, stack, state=None):
        """Each lane owns its journal until the entire worker group has joined."""
        vm = self.vm
        count, used = run.count, run.used
        run.count = run.active = run.used = 0
        if run.closed:
            require(run.outer and self.empty_pool(stack) == run.outer, 'changed worker pool')
            # Install new open rows only after removing the previous top.
            token, _ = stack.pop()
            del self.pool_owners[token]
            del vm.objects[run.outer]
            run.closed = 0
            self.objc_calls += 1
            vm.events['objc_msgSend'] += 1
            vm.events['msg.release'] += 1
        if not count:
            if used:
                self._send_history(run, used, state)
            return
        stages = bytes(run.stages)[:count]
        objects, tokens = run.objects, run.tokens
        sizes = vm.sizes.other
        # A closed row could never have acquired a weak or strong reference.
        # Its private storage still appears in the normal guest sizes table.
        # Publish all open rows in allocation order, outermost first.
        for i, stage in enumerate(stages):
            if stage <= POOL_RELEASE:
                sizes[objects[i]] = 32
            if stage != POOL_ALLOC:
                sizes[tokens[i]] = 8
            if stage in (POOL_ALLOC, POOL_INIT):
                vm.objects[objects[i]] = ['NSAutoreleasePool', tokens[i] or None, 1]
            if stage in (POOL_INIT, POOL_PUSH):
                stack.append((tokens[i], []))
                if stage == POOL_INIT:
                    self.pool_owners[tokens[i]] = objects[i]
        pushes, pops = stages.count(POOL_PUSH), stages.count(POOL_POP)
        allocs = count - pushes - pops
        released = stages.count(POOL_RELEASE)
        messages = allocs + stages.count(POOL_INIT) + 2*released
        self.objc_calls += messages + pushes + 2*pops
        if pushes or pops:
            vm.events['objc_autoreleasePoolPush'] += pushes + pops
            vm.events['objc_autoreleasePoolPop'] += pops
        if allocs:
            vm.events['objc_msgSend'] += messages
            vm.events['msg.alloc'] += allocs
            vm.events['msg.release'] += released
        if used:
            self._send_history(run, used, state)

    def _send_history(self, run, used, state):
        # Only construct the suffix that can remain in the diagnostic deques.
        # Worker queries and resource operations can cross pool boundaries.
        vm = self.vm
        keep = max(vm.last_selectors.maxlen, vm.recent.maxlen)
        for code in run.order[max(0, used-keep):used]:
            if code == LOG_EMPTY_POOL:
                ptr, name = run.outer, 'release'
            elif code == LOG_HEAP:
                ptr, name = self.heap_queries.receiver, HEAP_QUERY
            elif code & LOG_RESOURCE:
                token = state.resource_sends[code & ~LOG_RESOURCE]
                ptr, name = token & ~15, RESOURCE_METHODS[token & 15]
            elif code & LOG_DESCRIPTOR:
                ptr = run.descriptor if code & 3 else run.command_class
                name = COMMAND_OPS[code & 3]
            elif code & LOG_PLACEMENT:
                ptr, name = run.placements.contents.rows[code & ~LOG_PLACEMENT][1], PLACE_BUFFER
            elif code & LOG_PASS:
                passes, n = run.passes.contents, code & ~LOG_PASS
                ptr, name = passes.tokens[n], ATTACHMENT_OPS[passes.ops[n]]
            elif code & LOG_RENDER:
                ptr, name = run.render.contents.receiver, ENCODER_OPS[code & ~LOG_RENDER]
            else:
                stage = code & 3
                name = ('', 'alloc', 'init', 'release')[stage]
                ptr = run.receiver if stage == POOL_ALLOC else run.objects[code >> 2]
            vm.last_selectors.append(name)
            vm.recent.append('msg ' + name + ' ' + hex(ptr))

    def capture_host(self, ptr, op, kind, data):
        """Learn a single immutable selector only after its checked host service."""
        vm, host = self.vm, self.host
        if (self.message_index is None or not self.ownership or vm.pending_graphics
                or vm.callbacks.deallocators or ptr != self.state.args[0]
                or not vm.objc.registered or ptr in vm.objc.records
                or ptr in vm.swift or ptr in vm.abi.immortal or type(data) is not dict
                or vm.objc._selector_names.get(self.state.args[1]) != op):
            return
        obj = vm.objects.get(ptr)
        if not obj or obj[0] != kind or obj[1] is not data:
            return
        if kind == 'NSLock':
            from lock_owners import FoundationLock
            cls = vm.objc.records.get(vm.objc.cls(kind))
            cell = data.get('guard')
            if (not cls or not cls.is_host or cls.name != kind or
                    type(cell) is not FoundationLock or not self._lock_tables):
                return
            # The registry is complete before any first send. A category
            # that overrides one operation must never inherit a learned tag.
            if vm.objc.lookup(cls.address, op):
                return
            self.lock_cell = cell
            host.receiver, host.guard = ptr, ct.addressof(cell)
        else:
            if (kind != 'MTLComputePipelineState' or kind in vm.objc.classes or
                    type(obj) is not NativeResource or obj.slot is None):
                return
            value = data.get(op)
            if type(value) is not int or not 0 < value < (1 << 32):
                return
            shift = 0 if op == 'maxTotalThreadsPerThreadgroup' else 32
            slot = obj.slot
            slot.length = (slot.length & ~(0xffffffff << shift)) | (value << shift)
        host.selectors[HOST_OPS.index(op)] = self.state.args[1]

    def _flush_host(self, codes=b'', receiver=0):
        """Merge chronological tails without constructing a history per message."""
        h, vm = self.host, self.vm
        count, h.used = h.used, 0
        ops = bytes(h.codes)[:count]
        self.objc_calls += count
        vm.events['objc_msgSend'] += count
        for code in set(ops):
            n = ops.count(code)
            vm.events[HOST_EVENTS[code]] += n
            if code >= len(HOST_OPS):
                index = code - len(HOST_OPS)
                self.interleaved_queries += n
                if index < 4:
                    self.texture_links += n
                elif index < 9:
                    self.storage_queries += n
                else:
                    self.texture_calls += n
        # Walk backwards from the last encoder message. Each service stores
        # the number of encoder messages that had completed at that point.
        tail, recent, i, j = [], [], len(codes), count
        while (i or j) and len(tail) < max(vm.last_selectors.maxlen, vm.recent.maxlen):
            if j and h.positions[j-1] == i:
                j -= 1
                name, token = INTERLEAVED_OPS[ops[j]], h.receivers[j]
            else:
                i -= 1
                name, token = ENCODER_OPS[codes[i]], receiver
            tail.append(name)
            if len(recent) < vm.recent.maxlen:
                recent.append('msg ' + name + ' ' + hex(token))
        vm.last_selectors.extend(reversed(tail))
        vm.recent.extend(reversed(recent))

    def capture_draw(self, cmd, state, op, length, indexed):
        """Arm only from a successful checked indirect send, after guest IMP lookup."""
        index = self.message_index
        if index is None or not state.get('retainedReferences'):
            return
        vm, gate, run = self.vm, self.state, self.draws
        if (vm.callbacks.deallocators or cmd in vm.encoder.borrowed
                or not vm.objc.registered or vm.objc._selector_names.get(gate.args[1]) != op
                or gate.args[0] != state['encoder'] or gate.args[0] in vm.objc.records
                or 'MTLRenderCommandEncoder' in vm.objc.classes):
            return
        # All arguments except the indirect offset are fixed by this send.
        # Use subtraction here so UINT64_MAX can never wrap past the bound.
        n = 7 if indexed else 4
        run.index, run.offset_reg = index, n
        run.prefix[:n] = gate.args[:n]
        run.last = length - (20 if indexed else 16)
        run.previous, run.dense = gate.args[n], 1
        self.draw_context = state, op
        run.limit = min(MAX_DRAWS, 65536 - len(state['records']))

    def _flush_draws(self):
        # Never let another Python service, guest callback or scheduler slice
        # observe a partially recorded stream. No pointer crosses from ARM64.
        state, op = self.draw_context
        self.draw_context = None
        run = self.draws
        count = run.used
        run.used = run.limit = 0
        if not count:
            return
        records, draws = state['records'], state['draws']
        record, draw = records[-1], draws[-1]
        from metal_abi import DrawCommands, DrawHistory
        offsets = memoryview(run.offsets).cast('B').cast('Q')[:count]
        # A compact run only owns copies of the checked host record and
        # validated offsets. Keep the ordinary list for very short sequences.
        if count >= 16 and type(records) is list:
            state['records'] = records = DrawCommands(records)
            state['draws'] = draws = DrawHistory(draws)
        if type(records) is DrawCommands:
            if run.dense and count >= 16:
                records.dense(record, count+1, run.previous)
            else:
                records.indirect(record, offsets)
        else:
            field = 2 if draw['indexed'] else 0
            for offset in offsets:
                item = type(record).from_buffer_copy(record)
                item.args[field] = offset
                records.append(item)
        if type(draws) is DrawHistory:
            draws.indirect(draw, offsets)
        else:
            draws.extend(dict(draw, indirectOffset=offset) for offset in offsets)
        self.render_calls += count
        self._messages(state, op, count)

    def capture_encoder(self, cmd, state, op, token=0, slot=0, *, render=False, resources=()):
        """Learn only from a checked send on a host-owned encoder."""
        index, code = self.message_index, ENCODER_INDEX.get(op)
        if (index is None or code is None or self.ownership is None or
                render != (code >= len(COMPUTE_OPS))):
            return
        vm, args, run = self.vm, self.state.args, self.bindings
        receiver, selector = args[:2]
        kind = 'MTLRenderCommandEncoder' if render else 'MTLComputeCommandEncoder'
        # A registered guest class could implement just one of the selectors
        # we are about to combine. In that case resolve *every* send normally.
        # Borrowed commands register the checked identity through
        # _hold without acquiring a reference. A potential last release
        # flushes the run first. Commit checks the identity before use.
        borrowed = cmd in vm.encoder.borrowed
        if (state.get('retainedReferences') != int(not borrowed)
                or vm.callbacks.deallocators or not vm.objc.registered
                or receiver != state['encoder'] or receiver in vm.objc.records
                or kind in vm.objc.classes
                or vm.objc._selector_names.get(selector) != op):
            return
        epoch = state.get('_bindingEpoch')
        if epoch is None:
            if self.binding_epoch == (1 << 64) - 1:
                return
            self.binding_epoch += 1
            state['_bindingEpoch'] = epoch = self.binding_epoch
        bindings = state['buffers'] if render else state['computeBindings']
        if self.slot_owner is not bindings or run.epoch != epoch or run.receiver != receiver:
            self.slot_owner = bindings
            run.valid_slots = 0
            if render:
                ct.memset(ct.addressof(run.buffers), 0, ct.sizeof(run.buffers))
        for token in (token,) if token else resources:
            if not token:
                continue
            obj = vm.objects[token]
            if type(obj) is NativeResource and obj.slot is not None:
                obj.slot.binding_epoch = epoch
                obj.slot.device = state['device']
                if obj.kind == 'MTLBuffer':
                    obj.slot.length = obj.data['length']
                    if code in (BUFFER, OFFSET) and slot < 31:
                        run.buffers[slot] = token
                        run.valid_slots |= 1 << slot
                    elif render and op in RENDER_BUFFER_SLOTS and slot < 31:
                        run.buffers[slot + (31 if op.startswith('setFragment') else 0)] = token
        # Slot identity belongs to this encoder, independent of
        # command-wide holds. Any replacement invalidates its individual bit.
        run.device = state['device']
        run.selectors[code] = selector
        run.receiver, run.index, run.epoch = receiver, index, epoch
        if render and state['pipeline']:
            # 0 means no checked pipeline, 1 means unrestricted, 2..4
            # encode point, line and triangle topology classes.
            topology = vm.objects[state['pipeline']][1].get('topology', 0)
            run.pipeline = 1 + topology if topology in (0, 1, 2, 3) else 0
        else:
            run.pipeline = int(bool(state['pipeline']))
        run.render = render
        if render:
            run.visibility = state.get('visibilityBuffer', 0)
            if op == 'setRenderPipelineState:' and token == state['pipeline']:
                obj = vm.objects[token]
                if type(obj) is NativeResource and obj.slot is not None:
                    obj.slot.storage_info = run.pipeline
        if render and borrowed and self.state.pools:
            # Remember only guest identities. A context switch must not
            # extend a command's lifetime or pin a completed encoder.
            thread = vm.extension.threads.current
            state['_bindingOwner'] = thread.ident
            thread.render_target = (receiver, cmd, epoch, index)
            self.pools.render = self.state.bindings
            self.pools.outer = self.empty_pool(vm.pools)
        self.binding_context = state, cmd
        run.limit = min(MAX_BINDINGS, 65536 - len(state['records']))

    def worker_render(self, thread):
        """Give one private journal to the last checked owner of a live encoder."""
        vm = self.vm
        receiver, cmd, epoch, index = thread.render_target
        obj = vm.objects.get(receiver)
        command = vm.objects.get(cmd)
        if (not obj or obj[0] != 'MTLRenderCommandEncoder' or obj[1] != cmd or not command
                or command[0] != 'MTLCommandBuffer' or cmd not in vm.encoder.borrowed):
            thread.render_target = None
            return
        state = command[1]
        if 'openChildren' in state:
            state = state['openChildren'].get(receiver)
        if (not state or state['encoder'] != receiver or state.get('_bindingEpoch') != epoch
                or state.get('_bindingOwner') != thread.ident or state.get('retainedReferences') != 0
                or command[1].get('status', 0)):
            thread.render_target = None
            return
        if (not vm.objc.registered or receiver in vm.objc.records
                or 'MTLRenderCommandEncoder' in vm.objc.classes or vm.callbacks.deallocators):
            return
        borrowed = vm.encoder.borrowed[cmd]
        pipeline = state['pipeline']
        if pipeline and (pipeline not in borrowed or borrowed[pipeline] is not vm.objects.get(pipeline)):
            return
        visibility = state.get('visibilityBuffer', 0)
        if visibility and (visibility not in borrowed or borrowed[visibility] is not vm.objects.get(visibility)):
            visibility = (1 << 64) - 1  # Never treat a stale target as nil.
        run = BindingRun(receiver=receiver, epoch=epoch, index=index, device=state['device'], render=1,
                         visibility=visibility, read=self.bindings.read, s0=S0,
                         limit=min(MAX_BINDINGS, 65536-len(state['records'])),
                         sources=ct.addressof(self.ownership.slots))
        ct.memmove(run.selectors, self.bindings.selectors, ct.sizeof(run.selectors))
        if pipeline:
            topology = borrowed[pipeline][1].get('topology', 0)
            run.pipeline = 1 + topology if topology in (0, 1, 2, 3) else 0
        for (stage, slot), token in state['buffers'].items():
            if (stage in (23, 28) and 0 <= slot < 31 and token and token in borrowed
                    and borrowed[token] is vm.objects.get(token)):
                run.buffers[slot + (31 if stage == 28 else 0)] = token
        return run, state, cmd

    def _flush_bindings(self):
        state, cmd = self.binding_context
        self.binding_context = None
        self.publish_bindings(self.bindings, state, cmd)

    def publish_bindings(self, run, state, cmd):
        count, sends, size = run.used, run.message_count, run.byte_count
        run.used = run.limit = run.message_count = run.byte_count = 0
        if not count:
            return
        vm = self.vm
        if run.pending_count:
            # A synchronous service, a final release or the end of the slice
            # drains new holds before observing the owner or its count.
            pending = run.pending[:run.pending_count]
            run.pending_count = 0
            if run.sources:
                pending = dict.fromkeys(pending)
            for token in pending:
                obj = vm.objects[token]
                require(type(obj) is NativeResource and obj.slot is not None
                        and obj.data['device'] == state['device'], 'stale encoder binding')
                if run.sources:
                    require(cmd in vm.encoder.borrowed and not obj.slot.pending, 'stale worker binding')
                    obj.slot.binding_epoch = run.epoch
                else:
                    require(obj.slot.pending and obj.slot.binding_epoch == run.epoch, 'stale binding epoch')
                    obj.slot.pending = 0
                vm.encoder._hold(cmd, token)
            self.reused_bindings += len(pending)
        # One independent snapshot per batch. C only supplies scalar
        # fields, and host code resolves handles after all holds are live.
        from metal_abi import Record
        rows = list((Record * count).from_buffer_copy(run.records))
        codes = bytes(run.messages)[:sends]
        tokens = run.tokens[:count]
        payload = None
        if size:
            payload = (ct.c_ubyte * size).from_buffer_copy(run.payload)
            state['data'].append(payload)
        if run.render:
            selectors, events, indexed, inline_bytes, ranges, direct = _render_layout(codes)
            # Range messages expand to scalar rows but remain one event.
            row_ops = bytes(run.codes)[:count]
            row_selectors = selectors if row_ops == codes else _binding_layout(row_ops)[0]
            states = vm.encoder.retained_render_bindings(state, rows, row_selectors, tokens, payload)
            self.indexed_draws += indexed
            self.inline_bytes += inline_bytes
            self.range_calls += ranges
            self.range_records += count - sends + ranges
            indirect = events['msg.'+INDIRECT_INDEXED]
            self.render_bindings += sends - states - indexed - indirect - direct
            self.direct_draws += direct
            self.float_sends += events['msg.'+FLOAT_OPS[0]] + events['msg.'+FLOAT_OPS[1]]
            self.render_calls += indirect
            self.render_states += states
        else:
            selectors, events, dispatches, barriers = _binding_layout(codes)
            self._compute_records(state, rows, codes, tokens, payload)
            self.compute_bytes += codes.count(COMPUTE_BYTES)
            self.threadgroup_lengths += codes.count(THREADGROUP_MEMORY)
            self.dispatch_calls += dispatches
            self.barrier_calls += barriers
            self.binding_calls += count - dispatches - barriers
        if run.sources:
            # Rebuild the parent's offset slots after any worker mutation.
            # Its ordered pool log supplies the diagnostic tail separately.
            self.slot_owner = None
            self.objc_calls += sends
            self.state.inline_calls += sends
            vm.events['objc_msgSend'] += sends
            vm.events.update(events)
        elif self.pools.render:
            # The same log as on workers preserves interleaved pool
            # boundaries and resource reads, including range operations.
            self.objc_calls += sends
            vm.events['objc_msgSend'] += sends
            vm.events.update(events)
        elif self.host.used:
            self.objc_calls += sends
            vm.events['objc_msgSend'] += sends
            vm.events.update(events)
            self._flush_host(codes, state['encoder'])
        elif len(events) == 1:
            self._messages(state, selectors[0], sends)
        else:
            # A mixed batch can be longer than either bounded history. Keep
            # the exact chronological tail and count even discarded events.
            self.objc_calls += sends
            vm.events['objc_msgSend'] += sends
            vm.events.update(events)
            vm.last_selectors.extend(selectors[-vm.last_selectors.maxlen:])
            suffix = hex(state['encoder'])
            vm.recent.extend([RECENT_MESSAGES[c] + suffix for c in codes[-vm.recent.maxlen:]])

    def _compute_records(self, state, rows, codes, tokens, payload):
        from metal_abi import Record
        vm = self.vm
        buffers = vm.metal_abi.buffers
        slots, bindings = state['buffers'], state['computeBindings']
        offset = 0
        # Offsets update the slot's effective Buffer binding, never its
        # earlier command, which must keep the original offset.
        for record, code, token in zip(rows, codes, tokens):
            if code == BUFFER:
                record.a = buffers[token]['handle']
                slots[12, record.slot] = token
                bindings[record.slot] = record
            elif code == COMPUTE_BYTES:
                record.data = ct.addressof(payload) + offset
                offset += (record.length + 7) & -8
                slots.pop((12, record.slot), None)
                bindings[record.slot] = record
            elif code == THREADGROUP_MEMORY:
                state['indirectUnsupportedBindings'] = True
            elif code == OFFSET:
                binding = Record(12, record.slot, buffers[token]['handle'])
                binding.args[0] = record.args[0]
                bindings[record.slot] = binding
            elif code == PIPELINE:
                state['pipeline'] = token
                record.a = vm.pipeline.compute[token]
            elif code in (TEXTURE, SAMPLER):
                state['indirectUnsupportedBindings'] = True
                record.a = vm.metal_abi.textures[token] if code == TEXTURE else vm.pipeline.native(token)
            elif code == INDIRECT:
                record.a = buffers[token]['handle']
        state['records'].extend(rows)

    def capture_texture(self, receiver, op):
        """Keep only a short snapshot of scalar getters on one host-owned texture."""
        vm, run, index = self.vm, self.texture, self.message_index
        if (index is None or not self.ownership or not vm.objc.registered or vm.pending_graphics
                or receiver != self.state.args[0] or receiver in vm.objc.records
                or 'MTLTexture' in vm.objc.classes or vm.callbacks.deallocators):
            return
        obj = vm.objects.get(receiver)
        if (type(obj) is not NativeResource or obj.slot is None or obj.kind != 'MTLTexture'
                or type(obj.data) is not dict):
            return
        frozen = vm.objc._selector_names
        if frozen.get(self.state.args[1]) != op:
            return
        # Registration can add new read-only literals. A writable name or
        # a second address for the same name always has a checked fallback.
        if len(frozen) != self.texture_names or self.query_ops is not TEXTURE_QUERIES:
            self.query_ops = TEXTURE_QUERIES
            names = {name: ptr for ptr, name in frozen.items() if name in TEXTURE_QUERIES}
            run.selectors[:] = tuple(names.get(name, 0) for name in TEXTURE_QUERIES)
            self.texture_names = len(frozen)
        values = tuple(obj.data.get(name, TEXTURE_DEFAULTS[name]) for name in TEXTURE_QUERIES)
        if all(type(v) is int and 0 <= v < 1 << 64 for v in values):
            run.values[:] = values
            run.index, run.receiver = index, receiver

    def capture_vertex(self, receiver, op, data):
        """Coalesce array getters and nil assignments on one host vertex descriptor."""
        from pipeline_abi import ATTR, LAYOUT, VERTEX
        vm, index, run = self.vm, self.message_index, self.vertex
        if (index is None or not self.ownership or not vm.objc.registered or vm.pending_graphics
                or receiver != self.state.args[0] or receiver in vm.objc.records
                or vm.callbacks.deallocators or not self._builtin_methods(VERTEX, VERTEX_GETTERS)):
            return
        frozen = vm.objc._selector_names
        if frozen.get(self.state.args[1]) != op:
            return
        if self.vertex_names != len(frozen):
            names = {name: ptr for ptr, name in frozen.items() if name in VERTEX_GETTERS + VERTEX_SET}
            run.getters[:] = tuple(names.get(k, 0) for k in VERTEX_GETTERS)
            run.setter = names.get(VERTEX_SET[0], 0)
            self.vertex_names = len(frozen)
        if not run.setter:
            return
        arrays = [None, None]
        for i, element in enumerate((ATTR, LAYOUT)):
            token = data.get(VERTEX_GETTERS[i], 0)
            run.arrays[i] = 0
            if not token:
                continue
            obj = vm.objects.get(token)
            kind = element + 'Array'
            if (not obj or obj[0] != kind or type(obj[1]) is not dict
                    or obj[1].get('element') != element or obj[1].get('count') != 31
                    or token in vm.objc.records or not self._builtin_methods(kind, VERTEX_SET)):
                return
            arrays[i] = obj[1]
            run.arrays[i] = token
        self.vertex_context = arrays
        run.index, run.receiver = index, receiver

    def _flush_vertex(self):
        vm, run, arrays = self.vm, self.vertex, self.vertex_context
        self.vertex_context = None
        count, receiver = run.used, run.receiver
        run.receiver = run.used = 0
        if not count:
            return
        self.vertex_calls += count
        self.objc_calls += count
        vm.events['objc_msgSend'] += count
        tokens = run.arrays[:]
        for code in run.codes[:count]:
            i, slot = divmod(code, 32)
            if slot == 31:
                op, ptr = VERTEX_GETTERS[i], receiver
            else:
                vm.pipeline.reset_vertex_slot(arrays[i], slot)
                op, ptr = VERTEX_SET[0], tokens[i]
            vm.events['msg.' + op] += 1
            vm.last_selectors.append(op)
            vm.recent.append('msg ' + op + ' ' + hex(ptr))

    def capture_color(self, receiver, op, data):
        """Read scalar fields only until another import or the next slice."""
        vm, run, index = self.vm, self.texture, self.message_index
        if (index is None or not self.ownership or not vm.objc.registered or vm.pending_graphics
                or receiver != self.state.args[0] or receiver in vm.objc.records
                or vm.callbacks.deallocators or type(data) is not dict):
            return
        frozen = vm.objc._selector_names
        if frozen.get(self.state.args[1]) != op:
            return
        # A category on a host class or its parent can implement just ONE
        # getter. Never infer the remaining selectors from the first send.
        cls = vm.objc.cls(COLOR_CLASS)
        if cls and any(not c.is_host or not c.methods.keys().isdisjoint(COLOR_QUERIES)
                       for c in vm.objc.hierarchy(cls)):
            return
        if len(frozen) != self.color_names:
            names = {name: ptr for ptr, name in frozen.items() if name in COLOR_QUERIES}
            self.color_selectors = tuple(names.get(name, 0) for name in COLOR_QUERIES)
            self.color_names = len(frozen)
        values = tuple(data.get(name) for name in COLOR_QUERIES[:-1])
        if not all(type(v) is int and 0 <= v <= 0xffffffff for v in values):
            return
        # Share the bounded scalar query buffer. No object handles are
        # returned and a setter always drains the run before mutation.
        self.query_ops = COLOR_QUERIES
        run.selectors[:] = self.color_selectors
        run.values[:] = values + (values[-1],)
        run.index, run.receiver = index, receiver

    def _flush_texture(self):
        run = self.texture
        count, receiver = run.used, run.receiver
        run.receiver = run.used = 0
        if not count:
            return
        self.objc_calls += count
        if self.query_ops is COLOR_QUERIES:
            self.color_queries += count
        else:
            self.texture_calls += count
        vm = self.vm
        vm.events['objc_msgSend'] += count
        suffix = ' ' + hex(receiver)
        for code in run.codes[:count]:
            name = self.query_ops[code]
            vm.events['msg.' + name] += 1
            vm.last_selectors.append(name)
            vm.recent.append('msg ' + name + suffix)

    def invalidate_pass(self, ptr):
        if self.pass_table is not None:
            slot = self.pass_table.slots[(ptr >> 4) & (PASS_SLOTS-1)]
            if slot.token == ptr:
                slot.token = 0

    def capture_pass(self, ptr, op):
        """Mirror only a checked, out-of-line descriptor or array.

        This is a bounded direct-mapped cache. A miss or a replacement is
        handled by the original send. A retained child remains independent
        when a pass replaces it or when its former parent dies.
        """
        vm = self.vm
        if (self.message_index is None or not self.state.pools or not self.inline
                or not ptr or ptr & 15 or vm.pending_graphics or not vm.objc.registered
                or self.state.args[0] != ptr or vm.callbacks.deallocators):
            return False
        obj = vm.objects.get(ptr)
        if (type(obj) is not NativeResource or obj.slot is None or obj.kind not in PASS_KINDS
                or ptr in vm.objc.records or vm.objc._selector_names.get(self.state.args[1]) != op):
            return False
        kind = PASS_KINDS.index(obj.kind)
        if not self._builtin_methods(obj.kind, PASS_NAMES[kind]):
            return False
        data = obj.data
        if kind == 1:
            if type(data) is not list or len(data) > 8:
                return False
            fields = data + [0] * (8 - len(data))
        elif type(data) is not dict:
            return False
        elif not kind:
            fields = [data.get(key, 0) for key in (*PASS_GETTERS, 'visibilityResultBuffer')]
        else:
            fields = [data.get(key, 0) for key in ('texture', 'resolveTexture', 'loadAction', 'storeAction')]
        if self.pass_table is None:
            self.pass_table = PassTable()
            self.passes.table = ct.pointer(self.pass_table)
            self.pools.passes = ct.pointer(self.passes)
        frozen = vm.objc._selector_names
        if self.pass_names != len(frozen):
            names = {name: p for p, name in frozen.items() if name in ATTACHMENT_OPS}
            self.pass_table.selectors[:] = [names.get(name, 0) for name in ATTACHMENT_OPS]
            self.pass_names = len(frozen)
        slot = self.pass_table.slots[(ptr >> 4) & (PASS_SLOTS-1)]
        slot.fields[:len(fields)] = fields
        slot.kind, slot.token, slot.lane = kind+1, ptr, 0
        obj.pass_slot = slot
        return True

    def publish_passes(self, run, *, worker=False):
        count = run.used
        run.used = 0
        self.attachment_calls += count
        self.pass_calls += count
        self.objc_calls += count
        self.state.inline_calls += count
        vm = self.vm
        vm.events['objc_msgSend'] += count
        for ptr, op, value in zip(run.tokens[:count], run.ops[:count], run.values[:count]):
            if worker and op >= 4:
                self.pass_table.slots[(ptr >> 4) & (PASS_SLOTS-1)].lane = 0
            if 4 <= op <= 8:
                vm.objects[ptr].data[ATTACH_FIELDS[op-4]] = value
            elif op in (11, 12):
                vm.encoder.unchanged_textures += 1
            elif 15 <= op < 19:
                vm.objects[ptr].data[PASS_DIMENSIONS[op-15]] = value
            vm.events['msg.'+ATTACHMENT_OPS[op]] += 1

    def capture_attachment(self, receiver, op, child):
        """A checked host send can start a bounded run on just one attachment."""
        if receiver == child and self.capture_pass(child, op):
            return
        vm, index = self.vm, self.message_index
        if (index is None or not self.ownership or vm.callbacks.deallocators or not vm.objc.registered
                or vm.pending_graphics or not child or receiver != self.state.args[0] or child in vm.objc.records):
            return
        obj = vm.objects.get(child)
        if (type(obj) is not NativeResource or obj.slot is None or obj.kind not in ATTACH_KINDS
                or type(obj.data) is not dict or not self._builtin_methods(obj.kind, ATTACH_OPS)):
            return
        # Method tables and the canonical, read-only selector names are
        # frozen at ObjC registration. Never cache a writable selector.
        frozen = vm.objc._selector_names
        selector = self.state.args[1]
        if frozen.get(selector) != op:
            return
        run = self.attachment
        if self.attachment_names != len(frozen):
            names = {name: ptr for ptr, name in frozen.items() if name in ATTACH_OPS}
            self.attachment_selectors = tuple(names.get(name, 0) for name in ATTACH_OPS)
            run.selectors[:] = self.attachment_selectors
            self.attachment_names = len(frozen)
        run.selectors[4] = self.attachment_selectors[4] if obj.kind == ATTACH_KINDS[-1] else 0
        run.links[0] = obj.data.get('texture', 0)
        run.links[1] = obj.data.get('resolveTexture', 0)
        # A repeated getter returns the exact value of this checked send.
        # Do not infer a parent from a setter or a previous descriptor.
        parent = receiver if receiver != child else 0
        run.index, run.parent, run.getter, run.child = index, parent, selector, child
        self.attachment_context = obj.data, child, parent, op

    def _flush_attachments(self):
        values, child, parent, getter = self.attachment_context
        self.attachment_context = None
        run = self.attachment
        count = run.used
        run.child = run.used = 0
        if not count:
            return
        vm = self.vm
        self.invalidate_pass(child)
        self.attachment_calls += count
        self.objc_calls += count
        vm.events['objc_msgSend'] += count
        for code, value in zip(run.codes[:count], run.values[:count]):
            if code:
                if code <= len(ATTACH_FIELDS):
                    values[ATTACH_FIELDS[code-1]] = value
                elif code > len(ATTACH_FIELDS) + 2:
                    vm.encoder.unchanged_textures += 1
                receiver, name = child, ATTACH_OPS[code-1]
            else:
                receiver, name = parent, getter
            vm.events['msg.'+name] += 1
            vm.last_selectors.append(name)
            vm.recent.append('msg '+name+' '+hex(receiver))

    def _messages(self, state, op, count):
        vm = self.vm
        vm.events['objc_msgSend'] += count
        vm.events['msg.' + op] += count
        self.objc_calls += count
        vm.last_selectors.extend([op] * min(count, vm.last_selectors.maxlen))
        recent = 'msg ' + op + ' ' + hex(state['encoder'])
        vm.recent.extend([recent] * min(count, vm.recent.maxlen))

    def remember_tlv(self, thread, descriptor, offset, address):
        if not self.inline_data:
            return
        slots = getattr(thread, '_tlv_cache', None)
        if slots is None:
            thread._tlv_cache = slots = TLVTable()
        i = ((descriptor >> 3) & (TLV_SLOTS - 1)) * 3
        slots[i:i+3] = descriptor, offset, address
        self.state.tlv = slots

    def _bind_locks(self, threads):
        # The original mapping remains in charge of every cold or contested
        # address. Publish only after a checked init, release or handoff.
        from lock_owners import LockOwners, RWSlots
        from threads import Threads
        from audio_abi import AudioABI
        if type(threads) is not Threads:
            return
        if threads.rw_slots is None:
            threads.rw_slots = RWSlots()
        self.state.rw_slots = threads.rw_slots.words
        if type(threads.mutex) is dict:
            threads.mutex = LockOwners(threads.mutex)
        if isinstance(threads.mutex, LockOwners):
            self.state.mutex_slots = threads.mutex.slots
        audio = getattr(self.vm, 'audio', None)
        if type(audio) is AudioABI:
            if type(audio.locks) is dict:
                audio.locks = LockOwners(audio.locks)
            if isinstance(audio.locks, LockOwners):
                self.state.unfair_slots = audio.locks.slots
        self._lock_tables = threads.mutex, getattr(audio, 'locks', None)

    def begin_slice(self):
        # A stale upper bound after heap growth merely sends a store to
        # LibSystem. Re-evaluate both bounds on every context switch.
        if self.ownership is not None:
            thread = self.vm.extension.threads.current
            if self._lock_tables is None:
                self._bind_locks(self.vm.extension.threads)
            self.state.thread = thread.ident
            self.state.tlv = getattr(thread, '_tlv_cache', None)
            # Key creation and deletion synchronously update the shared table.
            # Only the published guest base changes on a context switch.
            scheduler = self.vm.extension.threads
            self.state.tsd = 0
            self.state.pthread = (thread.pthread if scheduler.publish_tsd else thread.ident) if self._lock_tables else 0
            if getattr(scheduler, 'publish_tsd', False) and thread.tsd and hasattr(scheduler, 'active_keys'):
                self.state.tsd_keys = scheduler.active_keys
                self.state.tsd = thread.tsd
            self.ownership.stack, self.ownership.stack_size = thread.stack, thread.size
            self.ownership.heap_size = self.vm.heap_size
        self.refresh()

    def refresh(self):
        # A fork child must exec immediately. ARC can claim a pending value
        # only on the next import. Timed slices poll any attached window.
        system = self.vm.extension
        if self.arena:
            # These dictionaries can only change in synchronous services.
            self.arena.protect(system)
        thread = system.threads.current
        if self.ownership is not None:
            # A pool push or pop passes through Python, so we only need to
            # rebind on pool transitions and when entering a new slice.
            cell = thread._arc_return if getattr(system, 'arc_returns', False) and not self.vm.pools else None
            if cell is not self._return_cell:
                self._return_cell = cell
                self.state.arc_return = ct.pointer(cell) if cell is not None else None
        self.state.pending = self.vm.pending_graphics is not None
        self.state.enabled = int(getattr(system, 'fork_state', None) is None
                                 and (not thread.pending_return or bool(self.state.arc_return))
                                 and not getattr(self.vm.callbacks, 'deallocators', None))

    def _drain_messages(self):
        if self.state.resource_count:
            if self.pools.render:
                self.interleaved_queries += self.state.resource_count
            self.publish_resource_sends(self.state, ordered=bool(self.pools.used))
        if self.state.heap_hits:
            self.publish_heap_queries(self.state.heap_hits, ordered=bool(self.pools.used))
            self.state.heap_hits = 0
        if self.passes.used:
            self.publish_passes(self.passes)
        if self.pools.count or self.pools.used:
            if self.pools.render and (self.pools.closed or self.pools.count):
                self.render_pool_sends += self.bindings.message_count
            self._flush_pools()
        if self.draw_context:
            self._flush_draws()
        elif self.binding_context:
            self._flush_bindings()
            self.pools.render = None
        elif self.attachment_context:
            self._flush_attachments()
        elif self.texture.receiver:
            self._flush_texture()
        elif self.vertex_context:
            self._flush_vertex()
        if self.host.used:
            self._flush_host()
        self.pools.outer = 0

    def can_overlap_send(self, receiver, selector):
        vm = self.vm
        if not vm.objc or vm.objc._selector_names.get(selector) not in _WINDOW_MESSAGES:
            return False
        obj = vm.objects.get(receiver)
        if not obj or receiver in vm.objc.records or obj[0] in vm.objc.classes:
            return False
        return isinstance(obj[0], str) and (obj[0].startswith('MTL') or obj[0] == 'NSAutoreleasePool')

    def _fallback(self, uc, number):
        if self.window is not None and self.window.live:
            self.window.drain()
        self._drain_messages()
        if number == 0xffffffff:
            raise RuntimeError('failed to write an ARM64 import result')
        self.state.enabled = 0
        self.vm._trap(uc, number, None)
        self.refresh()

    def _unary(self, uc, index, value):
        if self.window is not None and self.window.live:
            self.window.drain()
        self.state.enabled = 0
        self._drain_messages()
        try:
            self.state.result = self.handlers[index](value)
        except Exception:
            name = self.vm.imports[self.state.gate + 8*index][1:]
            self.vm.recent.append((hex(uc.reg_read(LR)), name, hex(value)))
            raise
        if self.arena:
            self.refresh()
        else:
            self.state.enabled = 1
        if time.monotonic() >= self.vm.extension.threads.slice_end:
            uc.emu_stop()

    def _service(self, uc, index):
        vm, state = self.vm, self.state
        state.enabled = 0
        self._drain_messages()
        name, swift = self.services[index]
        if self.window is not None and self.window.live:
            # Side CPUs have no object, command, lock or allocator tables.
            # Stop for unrecognized sends, publication, callbacks and waits.
            if name != 'objc_msgSend' or not self.can_overlap_send(state.args[0], state.args[1]):
                self.window.drain()
        pending = vm.pending_graphics
        if pending is not None and pending.interrupt(name, args=state.args):
            # No part of this import (including event accounting) has run.
            self.refresh()
            return
        vm.events[name] += 1
        if swift:
            self.swift_calls += 1
        else:
            self.objc_calls += 1
        args = state.args[:]
        if name == 'objc_msgSend':
            self.message_index = index
        try:
            result = vm.service(name, *args)
            if name == 'objc_msgSend' and not self.pools.receiver and self.state.pools:
                self._capture_pool(args[0], args[1], result)
        except Exception:
            vm.recent.append((hex(uc.reg_read(LR)), name, *(hex(x) for x in args[:4])))
            raise
        finally:
            self.message_index = None
        if name in HASH_ARITY and getattr(vm.abi, 'lib', None) is not None:
            # The first call just completed through the checked Python path.
            # The ABI object owns the DLL for the lifetime of this guest.
            entry = state.entries[index]
            entry.function = ct.cast(getattr(vm.abi.lib, name), P)
            entry.reg = HASH_ARITY[name]
            entry.kind = HASH
        if getattr(vm.callbacks, 'deallocators', None):
            # The block trampoline snapshots the return registers before branching.
            if result is not None:
                uc.reg_write(X0, result & ((1 << 64)-1))
            vm.callbacks.drain_deallocators()
        elif result is not None:
            state.result = result
            state.write_result = 1
        self.refresh()
        # A host send may have flushed a partially built pool, removed
        # an inner one, or added objects. Recheck the actual top *after*
        # the service. A fallback, context switch or next send disarms it.
        if (name == 'objc_msgSend' and self.state.pools and vm.pools
                and not self.binding_context and not self.state.pending):
            self.pools.outer = self.empty_pool(vm.pools)
        if time.monotonic() >= vm.extension.threads.slice_end:
            uc.emu_stop()

    def pending_calls(self):
        # A stdout import can emit a checkpoint before the current slice
        # returns. Read native increments in place, without flushing events
        # or changing the state of the import bridge.
        math = unary = swift = nil_arc = 0
        for _, entry in self.slots:
            if entry.kind == UNARY:
                unary += entry.calls
            elif entry.kind == NIL_ARC:
                nil_arc += entry.calls
            elif entry.kind == HASH:
                swift += entry.calls
            elif entry.kind not in NON_MATH:
                math += entry.calls
        return math, unary, swift, nil_arc

    def collect(self):
        # Called on every exit from the emulator including errors and yields.
        self.state.enabled = 0
        self._drain_messages()
        if self.state.nil_messages != self.nil_messages:
            count = self.state.nil_messages - self.nil_messages
            self.vm.events['objc_msgSend'] += count
            self.objc_calls += count
            self.nil_messages += count
        if self.ownership is not None:
            totals = self.all_arc_counts()
            for name, n, old in zip(('objc_retain', 'objc_release', 'objc_storeStrong',
                                     'objc_retainAutoreleasedReturnValue', 'objc_autoreleaseReturnValue',
                                     'objc_retainAutoreleasedReturnValue'),
                                    totals, self.collected_arc, strict=True):
                if n != old:
                    self.vm.events[name] += n - old
                    self.objc_calls += n - old
            self.collected_arc = totals
        for name, entry in self.slots:
            if entry.calls:
                self.vm.events[name] += entry.calls
                if entry.kind == UNARY:
                    self.unary_calls += entry.calls
                elif entry.kind == NIL_ARC:
                    self.nil_arc_calls += entry.calls
                    self.objc_calls += entry.calls
                elif entry.kind == HASH:
                    self.swift_calls += entry.calls
                elif entry.kind == BULK_MEMORY:
                    self.bulk_calls += entry.calls
                elif entry.kind == PATTERN16:
                    self.pattern_calls += entry.calls
                elif entry.kind == SHORT_FORMAT:
                    self.format_calls += entry.calls
                elif entry.kind in CLOCK_KINDS:
                    self.clock_calls += entry.calls
                    if entry.kind == WALL_TIME:
                        self.vm.events['sys.116'] += entry.calls
                elif entry.kind == ARC_UNSAFE_CLAIM:
                    self.unsafe_claims += entry.calls
                elif entry.kind not in NON_MATH:
                    self.math_calls += entry.calls
                entry.calls = 0
