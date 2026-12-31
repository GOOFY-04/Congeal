"""Translate guest render-encoder selectors to ReverseMolten records.

The Windows host supplies an offscreen equivalent of an MTKView drawable.
The guest selects every pipeline, uniform, source texture, sampler and draw.
"""
import ctypes as ct
import hashlib
import math
import struct
import time
from contextlib import ExitStack

from unicorn.arm64_const import UC_ARM64_REG_D0 as D0, UC_ARM64_REG_X20 as SELF, UC_ARM64_REG_SP as SP
from unicorn.arm64_const import UC_ARM64_REG_S0 as S0
from image import require
from metal_abi import DrawCommands, Record, commit_for_wait, pack_records, pack_runs, slices, state_records
from readback import GRID_RUN_LIMIT, record_digests, record_widths
import indirect_compute
import command_queue
import pending_graphics
import submission_wait
import shared_event

RENDERER = '_$s6Pebble13WorldRendererC'
TITLE = RENDERER + '11renderTitle3cmd3rpdSo23MTLRenderCommandEncoder_pSo16MTLCommandBuffer_p_So0H14PassDescriptorCtF'
PASS = 'MTLRenderPassDescriptor'
COLOR = 'MTLRenderPassColorAttachmentDescriptor'
DEPTH = 'MTLRenderPassDepthAttachmentDescriptor'
STENCIL = 'MTLRenderPassStencilAttachmentDescriptor'
ATTACHMENT_DEFAULTS = {
    COLOR: dict(texture=0, loadAction=0, storeAction=0, clearColor=(0., 0., 0., 0.)),
    DEPTH: dict(texture=0, loadAction=0, storeAction=0, clearDepth=1.),
    STENCIL: dict(texture=0, loadAction=0, storeAction=0, clearStencil=0),
}
INDEXED = 'drawIndexedPrimitives:indexCount:indexType:indexBuffer:indexBufferOffset:'
INDIRECT = 'drawPrimitives:indirectBuffer:indirectBufferOffset:'
INDEXED_INDIRECT = 'drawIndexedPrimitives:indexType:indexBuffer:indexBufferOffset:indirectBuffer:indirectBufferOffset:'
ENC = 'MTLRenderCommandEncoder'
PARALLEL = 'MTLParallelRenderCommandEncoder'
STORE_ACTIONS = ('setColorStoreAction:atIndex:', 'setDepthStoreAction:', 'setStencilStoreAction:')
COMPUTE = 'MTLComputeCommandEncoder'
CMD = 'MTLCommandBuffer'
COMMAND_TIMES = ('kernelStartTime', 'kernelEndTime', 'GPUStartTime', 'GPUEndTime')
DEBUG_GROUPS = ('pushDebugGroup:', 'popDebugGroup')
ENCODER_MARKERS = DEBUG_GROUPS + ('insertDebugSignpost:',)
EVENT = 'MTLEvent'
FENCE = 'MTLFence'
PASS_FENCES = ('waitForFence:', 'updateFence:')
RENDER_FENCES = ('waitForFence:beforeStages:', 'updateFence:afterStages:')
DRAWABLE = 'CAMetalDrawable'

# Op numbers and record field order are the public ReverseMolten ABI (Ops.inc).
BINDINGS = {
    'setVertexTexture:atIndex:': (26, 'MTLTexture'),
    'setFragmentTexture:atIndex:': (31, 'MTLTexture'),
    'setVertexSamplerState:atIndex:': (27, 'MTLSamplerState'),
    'setFragmentSamplerState:atIndex:': (32, 'MTLSamplerState'),
}
BYTES = {'setVertexBytes:length:atIndex:': 24, 'setFragmentBytes:length:atIndex:': 29}
BUFFERS = {'setVertexBuffer:offset:atIndex:': 23, 'setFragmentBuffer:offset:atIndex:': 28}
OFFSETS = {'setVertexBufferOffset:atIndex:': 25, 'setFragmentBufferOffset:atIndex:': 30}
STRIDED = {
    'setVertexBuffer:offset:attributeStride:atIndex:': ('setVertexBuffer:offset:atIndex:', 58),
    'setVertexBytes:length:attributeStride:atIndex:': ('setVertexBytes:length:atIndex:', 59),
    'setVertexBufferOffset:attributeStride:atIndex:': ('setVertexBufferOffset:atIndex:', 60),
}
STRIDED_RANGE = 'setVertexBuffers:offsets:attributeStrides:withRange:'
BINDING_RANGES = {
    f'set{stage}{plural}': (f'set{stage}{individual}', kind, limit, stage == '')
    for stage in ('', 'Vertex', 'Fragment')
    for plural, individual, kind, limit in (
        ('Buffers:offsets:withRange:', 'Buffer:offset:atIndex:', 'MTLBuffer', 31),
        ('Textures:withRange:', 'Texture:atIndex:', 'MTLTexture', 128),
        ('SamplerStates:withRange:', 'SamplerState:atIndex:', 'MTLSamplerState', 16),
    )
}
BINDING_RANGES[STRIDED_RANGE] = ('setVertexBuffer:offset:atIndex:', 'MTLBuffer', 31, False)
EXTRA_STAGES = {
    f'set{stage}{binding}': (stage, kind)
    for stage in ('Object', 'Mesh')
    for binding, kind in (
        ('SamplerState:atIndex:', 'MTLSamplerState'), ('Texture:atIndex:', 'MTLTexture'),
        ('Buffer:offset:atIndex:', 'MTLBuffer'), ('BufferOffset:atIndex:', 'offset'),
    )
}


RASTER_RESOURCES = frozenset(('setRenderPipelineState:', 'setDepthStencilState:'))
RASTER_SCALARS = frozenset((
    'setTriangleFillMode:', 'setCullMode:', 'setFrontFacingWinding:', 'setDepthClipMode:',
    'setStencilReferenceValue:', 'setStencilFrontReferenceValue:backReferenceValue:',
    'setVisibilityResultMode:offset:', 'setViewport:', 'setScissorRect:',
    'setDepthBias:slopeScale:clamp:', 'setBlendColorRed:green:blue:alpha:',
))


def direct_invocations(op, dimensions):
    """Requested threads for dispatchThreads or dispatchThreadgroups."""
    return math.prod(dimensions[:3 if op == 18 else 6])


def compute_batches(records, limit=32 << 20):
    """Bound long compute-only submissions at independent encoder boundaries.

    Keep pipeline/binding state and barriers intact. A single large encoder
    stays whole. Never rewrite the grid, split a pass, or move an event.
    """
    if (type(records) is DrawCommands or not records
            or any(r.op not in (2, 4, 56) and not 11 <= r.op <= 21 for r in records)):
        yield records
        return
    start = encoder = used = work = 0
    for i, r in enumerate(records):
        if r.op in (2, 56):
            encoder, work = i, 0
        elif r.op in (18, 19):
            work += direct_invocations(r.op, r.args)
        elif r.op == 20:
            work += limit
        elif r.op == 4:
            if used and used + work > limit:
                yield records[start:encoder]
                start, used = encoder, 0
            used += work
    yield records[start:]


def command_interval(samples):
    """Merge split command buffers in host nanoseconds. Never invent a partial span."""
    if not samples:
        return (0, 0, 0, 0)
    def span(i):
        if any(not (0 < row[i] <= row[i+1]) for row in samples):
            return (0, 0)
        return min(row[i] for row in samples), max(row[i+1] for row in samples)
    return (*span(0), *span(2))


class EncoderABI:
    def __init__(self, vm):
        self.vm = vm
        self.last = {}
        self.active = {}
        self.borrowed = {}
        self.queues = command_queue.CommandQueues(self)
        self.events = {}
        self.shared_events = set()
        self.shared_count = self.event_host_signals = self.event_host_waits = self.event_notifications = 0
        self.fences = {}
        self.fence_count = self.fence_updates = self.fence_waits = 0
        self.event_signals = self.event_waits = self.event_count = 0
        self.debug_groups = self.debug_signposts = self.debug_peak = 0
        self.relaxed_debug_groups = False
        self.unmatched_debug_pops = self.unclosed_debug_groups = 0
        self.frame = None
        self.last_view = 0
        self.presented = 0
        self.first_present_time = self.latest_present_time = None
        self.unwritten_drawables = 0
        self.parallel_passes = self.parallel_children = self.max_parallel_children = 0
        self.depth_snapshots = 0
        self.lazy_color_slots = self.color_materializations = self.unchanged_textures = 0
        self.last_present_times = {}
        self.submissions=0
        self.vulkan_submissions=0
        self.backend_seconds=0.0
        self.readback_ns = 0
        self.readback_executor = None
        self.readback_copy_ns = self.readback_wait_ns = self.readback_frames = 0
        self.readback_after_submit = 0
        self._presenting = None
        self._present_queue = None
        self.overlap_present = False
        self.deferred_commands = self.deferred_ns = self.deferred_wait_ns = 0
        self.worker_waits = submission_wait.WaitStats()
        self.pack_ns = self.record_ns = self.commit_ns = self.wait_ns = 0
        self.multi_draws = self.multi_calls = 0
        self.packed_draw_savings = 0
        self.gpu_nanoseconds = self.gpu_timed_batches = 0
        self.longest_batch_seconds=0.0
        self.completed_draws=0
        self.completed_dispatches=0
        self.concurrent_encoders = set()
        self.completed_concurrent_encoders = self.completed_compute_barriers = 0
        self.indirect_dispatches=0
        self.direct_invocations = 0
        self.indirect_grids = 0
        self.readback_hash = None
        self.hashed_buffers = 0
        self.transfer_log = None
        self.digest_records = False
        self.readback_capture = None
        self.compute_replay = None
        self.transfer_log_truncated = False
        self.dispatch_log = []
        self.dispatch_log_truncated = False
        self.grid_runs = False
        self.grid_rows = 0
        self.on_complete = None
        self.on_present = None
        # Optional synchronous host submission after the producer is scheduled.
        # A successful GPU present may request an independent readback sample.
        self.present_gpu = None
        self.drawables = {}

    def close(self):
        # Drain both native handles on errors even if an earlier wait failed.
        # Never publish a frame as the guest and observer are being dismantled.
        with ExitStack() as cleanup:
            cleanup.callback(self._release_resources)
            if self._presenting is not None:
                frame, _ = self._presenting
                self._presenting = None
                self._present_queue = None
                if frame.get('readback', True):
                    cleanup.callback(self.vm.metal_abi.finish_download)
            threads = getattr(getattr(self.vm, 'extension', None), 'threads', None)
            if getattr(threads, 'submission', None) is not None:
                cleanup.callback(threads.submission.abandon)
                threads.submission = None
            pending = getattr(self.vm, 'pending_graphics', None)
            if pending is not None:
                cleanup.callback(pending.abandon)

    def _release_resources(self):
        for cmd in list(self.active):
            self._cancel(cmd)
        for view in list(self.drawables):
            self._discard(view)
        for ptr in list(self.events):
            self.release_event(ptr)
        for ptr in list(self.fences):
            self.release_fence(ptr)
        self.queues.close()

    def _new_fence(self, device, native):
        vm = self.vm
        vm.metal_abi._bind()
        handle = vm.metal.checked(vm.metal_abi.lib.rm_object(native, 2, 0))
        try:
            ptr = vm.obj(FENCE, dict(device=device))
            vm.ref(device, 1)
            self.fences[ptr] = handle
            self.fence_count += 1
            return ptr
        except BaseException:
            vm.metal.destroy(handle)
            raise

    def release_fence(self, ptr):
        handle = self.fences.pop(ptr, None)
        if handle:
            self.vm.metal.destroy(handle)
            self.vm.ref(self.vm.handle(ptr, FENCE)['device'], -1)

    def encode_fence(self, cmd, state, op, args):
        require(state['encoder'] and not state['status'] and cmd in self.active, 'inactive fence encoder')
        require(len(state['records']) < 65535, 'too many fence records')
        ptr = args[0]
        require(ptr in self.fences and self.vm.handle(ptr, FENCE)['device'] == state['device'],
                'wrong Metal fence device')
        stages = 0
        if op in RENDER_FENCES:
            stages = args[1]
            require(stages in (1, 2, 3), 'unsupported render fence stages')
        else:
            require(op in PASS_FENCES, 'invalid fence selector')
        self._hold(cmd, ptr)
        record = Record(op=39 if op.startswith('wait') else 40, a=self.fences[ptr])
        record.args[0] = stages
        state['records'].append(record)
        return 0

    def _new_event(self, device, native, shared=False):
        vm = self.vm
        vm.metal_abi._bind()
        if shared:
            shared_event.bind(vm)
        handle = vm.metal.checked(vm.metal_abi.lib.rm_object(native, 4 if shared else 3, 0))
        try:
            ptr = vm.obj(shared_event.SHARED if shared else EVENT, dict(device=device, completed=0))
            vm.ref(device, 1)
            self.events[ptr] = handle
            if shared:
                self.shared_events.add(ptr)
                self.shared_count += 1
            self.event_count += 1
            return ptr
        except BaseException:
            vm.metal.destroy(handle)
            raise

    def _event_info(self, ptr):
        return self.vm.handle(ptr, shared_event.SHARED if ptr in self.shared_events else EVENT)

    def release_event(self, ptr):
        handle = self.events.pop(ptr, None)
        if handle:
            info = self._event_info(ptr)
            self.shared_events.discard(ptr)
            for _, queue, block in info.pop('notifications', ()):
                self.vm.extension.queues.discard_event(queue, block)
            self.vm.metal.destroy(handle)
            self.vm.ref(info['device'], -1)

    def _encode_event(self, cmd, state, event, target, signal):
        require(not state['status'] and not state['encoder'], 'events must be encoded between passes')
        obj = self._event_info(event)
        require(event in self.events and obj['device'] == state['device'], 'wrong Metal event device')
        require(0 <= target < (1 << 64), 'invalid Metal event value')
        self._hold(cmd, event)
        record = Record(op=42 if signal else 41, a=self.events[event])
        record.args[0] = target
        state['records'].append(record)
        state.setdefault('events', []).append((event, target, signal))
        return 0

    def _event_values(self, state):
        # The launcher waits synchronously at commit. A signal in an
        # uncommitted command cannot arrive while this guest is blocked.
        # Validate in submission order, before sending anything to Vulkan.
        values = {}
        for ptr, target, signal in state.get('events', ()):
            current = values.get(ptr, self._event_info(ptr)['completed'])
            if signal:
                values[ptr] = max(current, target)
            elif current < target:
                raise NotImplementedError('Metal wait requires a future event signal')
        return values

    def _discard(self, view):
        current = self.drawables.pop(view)
        for name in ('drawable', 'rpd', 'depthStencilTexture', 'multisampleColorTexture'):
            self.vm.ref(current.get(name, 0), -1)

    def _current(self, view, info, op):
        """A view owns one drawable and its optional auxiliary targets until reconfiguration."""
        vm = self.vm
        width, height = map(int, info['drawableSize'])
        if not width or not height or not info['device']:
            if view in self.drawables:
                self._discard(view)
            return 0
        pixel = info['colorPixelFormat']
        samples = info.get('sampleCount', 1)
        depth_format = info.get('depthStencilPixelFormat', 0)
        if (op == 'multisampleColorTexture' and (samples == 1 or not pixel)
                or op == 'depthStencilTexture' and not depth_format):
            return 0
        require(pixel in (80, 81, 90, 94, 115), 'unsupported drawable format')
        require(depth_format in (0, 250, 252, 260), 'unsupported view depth/stencil format')
        key = info['device'], width, height, pixel, samples, depth_format, bool(info.get('framebufferOnly', 1))
        current = self.drawables.get(view)
        if current and current['key'] != key:
            self._discard(view)
            current = None
        if not current:
            def texture(fmt, count, private):
                desc = vm.obj('MTLTextureDescriptor', dict(pixelFormat=fmt, width=width, height=height,
                              usage=4 if private else 5, mipmapLevelCount=1, storageMode=2 if private else 0,
                              textureType=4 if count > 1 else 2, sampleCount=count))
                try:
                    return vm.metal_abi.send(info['device'], 'newTextureWithDescriptor:', (desc,))
                finally:
                    vm.ref(desc, -1)

            with ExitStack() as cleanup:
                target = texture(pixel, 1, False)
                vm.handle(target, 'MTLTexture')['framebufferOnly'] = int(key[-1])
                drawable = vm.obj(DRAWABLE, dict(texture=target, view=view))
                vm.objc.owned_arrays[drawable] = (target,)
                cleanup.callback(vm.ref, drawable, -1)
                ms = texture(pixel, samples, True) if samples > 1 else 0
                if ms:
                    cleanup.callback(vm.ref, ms, -1)
                depth = texture(depth_format, samples, True) if depth_format else 0
                if depth:
                    cleanup.callback(vm.ref, depth, -1)
                current = dict(key=key, texture=target, rpd=0, drawable=drawable,
                               multisampleColorTexture=ms, depthStencilTexture=depth)
                self.drawables[view] = current
                cleanup.pop_all()
        if op != 'currentRenderPassDescriptor':
            return current['drawable' if op == 'currentDrawable' else op]
        # A retained descriptor or child from a previous access must remain
        # independent of later clears, target changes and drawable resizing.
        previous = current['rpd']
        current['rpd'] = self._pass(vm.obj(PASS), view=True)
        if previous:
            vm.ref(previous, -1)
        desc = vm.handle(current['rpd'], PASS)
        color = vm.handle(desc['colorAttachments'], COLOR+'Array')[0]
        ms, depth = current['multisampleColorTexture'], current['depthStencilTexture']
        self._view_attachment(color, ms or current['texture'], current['texture'] if ms else 0,
                              2 if ms else 1, clearColor=info.get('clearColor', (0.,0.,0.,1.)))
        self._view_attachment(desc['depthAttachment'], depth, 0, 0, clearDepth=info.get('clearDepth', 1.))
        self._view_attachment(desc['stencilAttachment'], depth if depth_format == 260 else 0, 0, 0,
                              clearStencil=info.get('clearStencil', 0))
        if vm.pools:
            vm.autorelease(vm.ref(current['rpd'], 1))
        return current['rpd']

    def _view_attachment(self, ptr, texture, resolve, store, **clear):
        vm = self.vm
        value = vm.objects[ptr][1]
        if gate := getattr(vm, 'native_gate', None):
            gate.invalidate_pass(ptr)
        value.update(texture=texture, resolveTexture=resolve, loadAction=2 if texture else 0,
                     storeAction=store, **clear)
        vm.objc.owned_arrays[ptr] = tuple(vm.ref(x, 1) for x in (texture, resolve) if x)

    def _hold(self, cmd, ptr):
        refs = self.active[cmd]
        if ptr not in refs:
            if cmd in self.borrowed:
                # Preserve the guest object identity without extending its
                # Metal lifetime. A recycled address must not pass validation.
                self.borrowed[cmd][ptr] = self.vm.objects[ptr]
                refs.add(ptr)
            else:
                refs.add(self.vm.ref(ptr, 1))

    def _command(self, device, queue=0, retained=True):
        state = dict(device=device, commandQueue=queue, status=0, records=[], data=[], draws=[], encoder=0,
                     retainedReferences=int(retained),
                     pipeline=0, textures={}, samplers={}, uniforms={}, buffers={},
                     targets=set(), present=0)
        cmd = self.vm.obj(CMD, state)
        if queue:
            self.vm.objc.owned_arrays[cmd] = (self.vm.ref(queue, 1),)
        self.active[cmd] = set()
        self._hold(cmd, device)
        if not retained:
            self.borrowed[cmd] = {}
        return cmd

    def release_command(self, cmd, state):
        if cmd in self.active:
            self._cancel(cmd)
            handlers = state.pop('scheduled', []) + state.pop('completed', [])
            if handlers and not getattr(self.vm, 'closing', False):
                self.vm.callbacks.discard_handlers(handlers)

    def make_encoder(self, kind, cmd):
        encoder = self.vm.obj(kind, cmd, True)
        self.vm.objc.owned_arrays[encoder] = (self.vm.ref(cmd, 1),)
        return encoder

    def finish_debug_groups(self, state, kind):
        key = 'commandDebugDepth' if kind == 'command' else 'encoderDebugDepth'
        depth = state.get(key, 0)
        if depth:
            require(self.relaxed_debug_groups, f'unclosed {kind} debug group')
            self.unclosed_debug_groups += depth
            state[key] = 0

    def debug_marker(self, state, op, args, encoder=True):
        """Keep command and encoder nesting separate. Never log guest strings."""
        require(not state['status'], 'debug marker on submitted command buffer')
        key = 'encoderDebugDepth' if encoder else 'commandDebugDepth'
        depth = state.get(key, 0)
        if op == 'popDebugGroup':
            if not depth and self.relaxed_debug_groups:
                self.unmatched_debug_pops += 1
                return 0
            require(depth, 'empty Metal debug group stack')
            state[key] = depth - 1
            return 0
        self.vm.handle(args[0], 'NSString')
        if op == 'pushDebugGroup:':
            require(depth < 256, 'too many nested Metal debug groups')
            state[key] = depth + 1
            self.debug_groups += 1
            self.debug_peak = max(self.debug_peak, depth + 1)
        else:
            require(encoder and op == 'insertDebugSignpost:', 'unexpected Metal debug marker')
            self.debug_signposts += 1
        return 0

    @staticmethod
    def _attachment_defaults(kind):
        return ATTACHMENT_DEFAULTS[kind].copy()

    def _attachment_copy(self, kind, source):
        vm = self.vm
        body = dict(vm.handle(source, kind)) if source else self._attachment_defaults(kind)
        new = vm.obj(kind, body)
        if body.get('texture') or body.get('resolveTexture'):
            vm.objc.owned_arrays[new] = tuple(vm.ref(body[k], 1) for k in ('texture', 'resolveTexture') if body.get(k))
        return new

    def _pass_dependencies(self, p, value):
        keys = ('colorAttachments', 'depthAttachment', 'stencilAttachment', 'visibilityResultBuffer')
        self.vm.objc.owned_arrays[p] = tuple(value[k] for k in keys if value.get(k))

    def _pass(self, p, source=None, *, view=False):
        vm = self.vm
        source = source or {}
        # A nil slot has the default values until an indexed getter needs
        # a distinct, mutable object. Never recycle a previously exposed child.
        items = vm.handle(source['colorAttachments'], COLOR+'Array') if source else [0]
        copies = [self._attachment_copy(COLOR, item) if item or view else 0 for item in items]
        self.lazy_color_slots += copies.count(0)
        colors = vm.obj(COLOR+'Array', copies)
        depth = self._attachment_copy(DEPTH, source.get('depthAttachment', 0))
        stencil = self._attachment_copy(STENCIL, source.get('stencilAttachment', 0))
        vm.objects[p][1] = dict(source, colorAttachments=colors, depthAttachment=depth, stencilAttachment=stencil)
        visibility = source.get('visibilityResultBuffer', 0)
        if visibility:
            vm.ref(visibility, 1)
        self._pass_dependencies(p, vm.objects[p][1])
        vm.objc.owned_arrays[colors] = tuple(child for child in copies if child)
        return p

    def _begin(self, cmd, state, rpd, *, parallel=False):
        vm = self.vm
        require(not state['status'] and not state['encoder'], 'render encoder already active')
        desc = vm.handle(rpd, PASS)
        array = desc['colorAttachments']
        colors = [vm.handle(p, COLOR) if p else ATTACHMENT_DEFAULTS[COLOR]
                  for p in vm.handle(array, COLOR + 'Array')]
        targets = [color['texture'] for color in colors]
        depth = vm.handle(desc['depthAttachment'], DEPTH) if 'depthAttachment' in desc else {}
        z = depth.get('texture', 0)
        stencil=vm.handle(desc['stencilAttachment'],STENCIL) if 'stencilAttachment' in desc else {}
        if stencil.get('texture'):
            require(stencil['texture']==z and vm.handle(z,'MTLTexture')['pixelFormat']==260,
                    'only shared depth/stencil attachments supported')
            require(all(stencil.get(k, 0) == depth.get(k, 0) for k in ('level', 'slice')),
                    'depth and stencil subresources differ')
        memory_only = not any(targets) and not z
        layers = desc.get('renderTargetArrayLength') or 1
        dimensions, samples = set(), set()
        resolves, outputs = [], set()
        deferred, stores = {}, {}
        attachments = [(i, value) for i, value in enumerate(colors)] + [(8, depth), (9, stencil)]
        for slot, attachment in attachments:
            ptr = attachment.get('texture', 0)
            action = attachment.get('storeAction', 0)
            require(action in (0, 1, 2, 3, 4), 'unsupported attachment store action')
            if action in (2, 3):
                require(ptr, 'missing multisample attachment')
            if not ptr:continue
            tex = vm.handle(ptr, 'MTLTexture')
            # MTLTextureUsageUnknown (0) permits render-target use. The
            # runtime has already checked the actual format and Vulkan usage.
            require(tex['device'] == state['device'] and (not tex['usage'] or tex['usage'] & 4),
                    'invalid render target')
            require(tex['pixelFormat'] != 261 and (slot >= 8) == (tex['pixelFormat'] in (250,252,260)),
                    'wrong attachment format')
            samples.add(tex.get('sampleCount', 1))
            level, layer = attachment.get('level', 0), attachment.get('slice', 0)
            require(0 <= level < tex.get('mipmapLevelCount', 1), 'invalid attachment level')
            plane = attachment.get('depthPlane', 0)
            if tex.get('textureType') == 7:
                require(slot < 8 and layer == 0 and 0 <= plane <= max(1, tex['depth'] >> level)-layers,
                        'invalid 3D color attachment plane range')
            else:
                require(not plane and 0 <= layer <= slices(tex)-layers, 'invalid attachment slice range')
            size = max(1, tex['width'] >> level), max(1, tex['height'] >> level)
            dimensions.add(size)
            destination = attachment.get('resolveTexture', 0)
            if action not in (2, 3) and not (action == 4 and destination):
                continue
            require(destination and tex.get('sampleCount', 1) > 1, 'missing resolve texture or samples')
            dst = vm.handle(destination, 'MTLTexture')
            require(dst.get('textureType') != 7 and dst['device'] == state['device']
                    and dst.get('sampleCount', 1) == 1 and
                    dst['pixelFormat'] == tex['pixelFormat'], 'invalid resolve target')
            mip, layer = attachment.get('resolveLevel', 0), attachment.get('resolveSlice', 0)
            require(0 <= mip < dst.get('mipmapLevelCount', 1) and 0 <= layer <= slices(dst)-layers,
                    'invalid resolve subresource')
            require((max(1, dst['width'] >> mip), max(1, dst['height'] >> mip)) == size,
                    'resolve dimensions differ')
            rec = Record(op=57, slot=slot, a=vm.metal_abi.textures[destination])
            rec.args[:3] = mip, layer, attachment.get('depthResolveFilter', 0)
            if action == 4:
                deferred[slot] = (rec, destination)
            else:
                resolves.append(rec)
                outputs.add(destination)
        if memory_only:
            size = desc.get('renderTargetWidth', 0), desc.get('renderTargetHeight', 0)
            count = desc.get('defaultRasterSampleCount', 0)
            require(min(size) > 0 and count in (1, 2, 4, 8, 16, 32, 64),
                    'missing render target or explicit area and sample count')
            dimensions.add(size)
            samples.add(count)
        require(len(dimensions)==1, 'attachment dimensions differ')
        width, height = next(iter(dimensions))
        # The runtime clips each nonzero axis to the selected mip. Preserve
        # the render area for load/store operations as well as the viewport.
        area = (min(desc.get('renderTargetWidth') or width, width),
                min(desc.get('renderTargetHeight') or height, height))
        if memory_only or layers > 1 or area != (width, height):
            extent = Record(op=62 if layers > 1 else 61)
            extent.args[:2] = area
            if memory_only:
                extent.args[3] = count
            if layers > 1:
                extent.args[2] = layers
            resolves.append(extent)
        require(len(samples)==1, 'attachment sample counts differ')
        visibility = desc.get('visibilityResultBuffer', 0)
        if visibility:
            info = vm.handle(visibility, 'MTLBuffer')
            require(info['device'] == state['device'], 'wrong visibility buffer device')
            resolves.append(Record(op=66, a=vm.metal_abi.buffers[visibility]['handle']))
        # Complete validation first. A failed descriptor must not leave prefix
        # records or retained resources on a reusable command buffer.
        state['visibilityBuffer'] = visibility
        state['depthSource'] = z if z and depth['loadAction'] == 1 else 0
        state['boundDepth'] = False
        for ptr in [*targets, z, visibility, *outputs, *(pair[1] for pair in deferred.values())]:
            if ptr:
                self._hold(cmd, ptr)
        state['targets'].update(outputs)
        state['storePrefix'] = len(state['records'])
        state['records'].extend(resolves)
        start = Record(op=3, b=vm.metal_abi.textures.get(z))
        for slot, target in enumerate(targets):
            if not target:
                continue
            state['targets'].add(target)
            color = colors[slot]
            record = Record(op=47, slot=slot) if slot else start
            record.a = vm.metal_abi.textures[target]
            record.args[:2] = color['loadAction'], color['storeAction']
            if color['storeAction'] == 4:
                stores[slot] = (record, 1)
            record.args[2] = color.get('level', 0)
            record.args[11] = color.get('depthPlane', 0) or color.get('slice', 0)
            record.floats[:4] = color['clearColor']
            if slot:
                state['records'].append(record)
        if z:
            require(max(depth.get('level', 0), depth.get('slice', 0)) <= 0xffff,
                    'depth subresource exceeds record range')
            start.slot = depth.get('level', 0) | (depth.get('slice', 0) << 16)
            start.args[3:7] = depth['loadAction'], depth['storeAction'], 7, 0
            start.floats[4] = depth['clearDepth']
            if depth['storeAction'] == 4:
                stores[8] = (start, 4)
            if stencil.get('texture'):
                start.args[7:11]=1,stencil['loadAction'],stencil['storeAction'],stencil['clearStencil']
                if stencil['storeAction'] == 4:
                    stores[9] = (start, 9)
        state['deferredStores'] = stores
        state['deferredResolves'] = deferred
        viewport = Record(op=33)
        viewport.floats[:] = (0, 0, *area, 0, 1)
        state['records'].extend([start, viewport])
        state['pipeline'] = 0
        state['textures'].clear()
        state['samplers'].clear()
        state['uniforms'].clear()
        # A fresh map also distinguishes encoders that reuse a guest address.
        state['buffers'] = {}
        state['extraStages'] = {}
        if parallel:
            state['parallelChildren'] = []
            state['openChildren'] = {}
            self.parallel_passes += 1
        state['encoder'] = self.make_encoder(PARALLEL if parallel else ENC, cmd)
        return state['encoder']

    def _snapshot_depth(self, cmd, state):
        """Sample loaded, read-only depth without a Vulkan attachment feedback loop."""
        source = state.get('depthSource', 0)
        if not source or not state['boundDepth']:
            return
        vm, gpu = self.vm, self.vm.metal_abi
        info = vm.handle(source, 'MTLTexture')
        if (info['pixelFormat'] not in (250, 252, 260) or info.get('textureType', 2) != 2
                or info.get('sampleCount', 1) != 1 or info.get('mipmapLevelCount', 1) != 1
                or not info.get('usage', 0) & 1):
            return
        # Read every state transition, including batched and parallel children.
        # Reject a writable pass. A snapshot of its initial depth would be stale.
        start = state['storePrefix']
        records = state['records']
        native = gpu.textures[source]
        reads = []
        writes = False
        for r in records[start:]:
            if r.op == 65:
                writes = False
            elif r.op in (43, 55):
                writes = bool(r.args[1])
            elif r.op in (37, 38, 45, 46) and writes:
                return
            elif r.op in (26, 31) and r.a == native:
                reads.append(r)
        if not reads:
            return
        require(len(records) + 3 < 65536, 'too many depth copy records')
        # This private copy is part of the same command buffer, after any
        # earlier producers. Keep the guest descriptor and test target intact.
        desc = vm.obj('MTLTextureDescriptor', dict(info, usage=1, storageMode=2))
        try:
            copy = gpu._texture(state['device'], desc)
        finally:
            vm.ref(desc, -1)
        self.active[cmd].add(copy)
        scratch = gpu.textures[copy]
        transfer = Record(op=7, a=native, b=scratch)
        transfer.args[10:12] = info['width'], info['height']
        if type(records) is DrawCommands:
            state['records'] = records = list(records)
        records[start:start] = [Record(op=1), transfer, Record(op=4)]
        for row in reads:
            row.a = scratch
        self.depth_snapshots += 1

    def _parallel(self, cmd, state, op, args):
        """Build one pass. Child command order is independent of finish order."""
        children, active = state['parallelChildren'], state['openChildren']
        if op == 'renderCommandEncoder':
            require(len(children) < 256, 'too many parallel render encoders')
            p = self.make_encoder(ENC, cmd)
            child = dict(encoder=p, status=0, device=state['device'], pipeline=0,
                         visibilityBuffer=state['visibilityBuffer'], depthSource=state['depthSource'],
                         retainedReferences=state['retainedReferences'], data=state['data'],
                         records=[], draws=[], textures={}, samplers={}, uniforms={}, buffers={}, extraStages={})
            children.append(child)
            active[p] = child
            self.parallel_children += 1
            self.max_parallel_children = max(self.max_parallel_children, len(active))
            return p
        if op in STORE_ACTIONS:
            return self._encode(cmd, state, op, args)
        if op in ENCODER_MARKERS:
            return self.debug_marker(state, op, args)
        if op != 'endEncoding':
            return NotImplemented
        require(not active, 'parallel render children still active')
        self.finish_debug_groups(state, 'encoder')
        # Validate even the last deferred store before mutating the stream.
        # Collapsing child runs is bounded by the command record limit.
        stores = state.get('deferredStores', {})
        actions = [record.args[i] for record, i in stores.values()]
        require(4 not in actions, 'unresolved attachment store action')
        nonempty = [c for c in children if c['records']]
        size = len(state['records']) + sum(len(c['records']) for c in nonempty)
        size += max(0, len(nonempty) - 1) + sum(x in (2, 3) for x in actions)
        require(size < 65536, 'too many parallel render records')
        for i, child in enumerate(nonempty):
            if i:
                state['records'].append(Record(op=65))
            state['boundDepth'] |= child.get('boundDepth', False)
            state['records'].extend(child['records'])
            for draw in child['draws']:
                state['draws'].append(draw)
        del state['openChildren'], state['parallelChildren']
        return self._encode(cmd, state, op, args)

    def _array(self, address, count):
        require(address and address <= (1 << 64) - 8*count, 'invalid binding array')
        return struct.unpack(f'<{count}Q', self.vm.uc.mem_read(address, 8*count))

    def _render_sampler_limit(self):
        extension = getattr(self.vm, 'extension', None)
        return 32 if getattr(extension, 'experimental_family', 0) in (4, 7) else 16

    def _range(self, cmd, state, op, args, compute):
        # On Darwin ARM64 an NSRange occupies two successive integer registers.
        single, kind, limit, kernel = BINDING_RANGES[op]
        if kernel != compute:
            return NotImplemented
        if not compute and kind == 'MTLSamplerState':
            limit = self._render_sampler_limit()
        buffer = kind == 'MTLBuffer'
        strided = op == STRIDED_RANGE
        at = 3 if strided else 2 if buffer else 1
        start, count = args[at:at+2]
        require(start <= limit and count <= limit-start and len(state['records'])+count <= 65536,
                'invalid binding range')
        if not count:
            return 0
        pointers = self._array(args[0], count)
        offsets = self._array(args[1], count) if buffer else (0,)*count
        strides = self._array(args[2], count) if strided else None
        # Validate and copy the entire guest array before retaining anything.
        for ptr, offset in zip(pointers, offsets):
            if ptr:
                desc = self.vm.handle(ptr, kind)
                require(desc['device'] == state['device'] and (not buffer or offset < desc['length']),
                        'invalid ranged resource device or offset')
        if not compute and not strided:
            # The entire array is already validated. Install each slot
            # without recursively going through selector dispatch.
            vm = self.vm
            for slot, (ptr, offset) in enumerate(zip(pointers, offsets), start):
                if ptr:
                    self._hold(cmd, ptr)
                if buffer:
                    handle = vm.metal_abi.buffers[ptr]['handle'] if ptr else None
                    self.bind_render_buffer(state, single, ptr, offset if ptr else 0, slot, handle)
                else:
                    handle = None
                    if ptr:
                        handle = vm.metal_abi.textures[ptr] if kind == 'MTLTexture' else vm.pipeline.native(ptr)
                    self.bind_render_image(state, single, ptr, slot, handle)
            if gate := getattr(vm, 'native_gate', None):
                gate.capture_encoder(cmd, state, op, render=True, resources=pointers)
            return 0
        encode = self._compute if compute else self._encode
        for slot, (ptr, offset) in enumerate(zip(pointers, offsets), start):
            values = (ptr, offset if ptr else 0, slot) if buffer else (ptr, slot)
            if strides is not None and strides[slot-start] != (1 << 64)-1:
                encode(cmd, state, 'setVertexBuffer:offset:attributeStride:atIndex:',
                       (*values[:2], strides[slot-start], slot))
            else:
                encode(cmd, state, single, values)
        return 0

    def _compute(self,cmd,state,op,args):
        vm=self.vm
        records=state['records']
        require(len(records)<65536,'too many compute records')
        if op=='setBuffer:offset:atIndex:':
            buf,off,slot=args[:3]
            require(slot<31,'compute buffer slot')
            handle=None
            if buf:
                desc=vm.handle(buf,'MTLBuffer')
                require(desc['device']==state['device'],'cross-device compute binding')
                self._hold(cmd,buf)
                require(off<desc['length'],'compute buffer offset')
                handle=vm.metal_abi.buffers[buf]['handle']
            if gate := getattr(vm, 'native_gate', None):
                # A range setter or nil unbind can bypass capture_encoder.
                gate.bindings.valid_slots &= ~(1 << slot)
            state['buffers'][12,slot]=buf
            record=Record(op=12,slot=slot,a=handle)
            record.args[0]=off
            state['computeBindings'][slot]=record
            records.append(record)
            if gate:
                gate.capture_encoder(cmd, state, op, buf, slot)
            return 0
        def resource(ptr,kind):
            require(vm.handle(ptr,kind)['device']==state['device'],'cross-device compute binding')
            self._hold(cmd,ptr)
            return ptr
        token = binding_slot = 0
        def triple(p):return struct.unpack('<3Q',vm.uc.mem_read(p,24))
        if op=='endEncoding':
            record=Record(op=4)
            state['encoder']=0
        elif op=='setComputePipelineState:':
            token=state['pipeline']=resource(args[0],'MTLComputePipelineState')
            record=Record(op=11,a=vm.pipeline.compute[args[0]])
        elif op in ('useResource:usage:', 'useResources:count:usage:'):
            if op == 'useResource:usage:':
                resources, usage = args[:1], args[1]
            else:
                address, count, usage = args[:3]
                require(count <= 4096, 'oversized compute resource list')
                resources = self._array(address, count) if count else ()
            require(usage and not usage & ~7, 'unsupported compute resource usage')
            for ptr in resources:
                kind = vm.objects.get(ptr, (None,))[0]
                require(kind in ('MTLTexture', 'MTLBuffer'), 'invalid compute resource type')
                resource(ptr, kind)
            return 0
        elif op=='executeCommandsInBuffer:withRange:':
            indirect_compute.encode(self,cmd,state,*args[:3])
            return 0
        elif op=='setBufferOffset:atIndex:':
            off,slot=args[:2]
            buf=state['buffers'].get((12,slot))
            require(buf and off<vm.handle(buf,'MTLBuffer')['length'],'compute buffer offset')
            record=Record(op=14,slot=slot)
            record.args[0]=off
            updated=Record(op=12,slot=slot,a=vm.metal_abi.buffers[buf]['handle'])
            updated.args[0]=off
            state['computeBindings'][slot]=updated
            token, binding_slot = buf, slot
        elif op=='setBytes:length:atIndex:':
            p,n,slot=args[:3]
            require(p and 0<n<=4096 and slot<31,'inline compute data')
            buf=ct.create_string_buffer(bytes(vm.uc.mem_read(p,n)))
            state['data'].append(buf)
            record=Record(op=13,slot=slot,data=ct.addressof(buf),length=n)
            if gate := getattr(vm, 'native_gate', None):
                gate.bindings.valid_slots &= ~(1 << slot)
            state['buffers'].pop((12,slot),None)
            state['computeBindings'][slot]=record
        elif op in ('setTexture:atIndex:','setSamplerState:atIndex:'):
            ptr,slot=args[:2]
            state['indirectUnsupportedBindings']=True
            tex=op=='setTexture:atIndex:'
            require(slot<(128 if tex else 16),'compute binding index')
            native=None
            if ptr:
                resource(ptr,'MTLTexture' if tex else 'MTLSamplerState')
                native=vm.metal_abi.textures[ptr] if tex else vm.pipeline.native(ptr)
            record=Record(op=15 if tex else 16,slot=slot,a=native)
            token = ptr
        elif op=='setThreadgroupMemoryLength:atIndex:':
            state['indirectUnsupportedBindings']=True
            require(args[1]<31,'threadgroup memory slot')
            record=Record(op=17,slot=args[1])
            record.args[0]=args[0]
        elif op in ('dispatchThreads:threadsPerThreadgroup:','dispatchThreadgroups:threadsPerThreadgroup:'):
            require(state['pipeline'],'missing compute pipeline')
            record=Record(op=18 if op.startswith('dispatchThreads:') else 19)
            record.args[:3]=triple(args[0])
            record.args[3:6]=triple(args[1])
        elif op=='dispatchThreadgroupsWithIndirectBuffer:indirectBufferOffset:threadsPerThreadgroup:':
            buf,off,threads=args[:3]
            resource(buf,'MTLBuffer')
            require(state['pipeline'] and off%4==0 and off+12<=vm.objects[buf][1]['length'],
                    'invalid indirect compute arguments')
            token = buf
            record=Record(op=20,a=vm.metal_abi.buffers[buf]['handle'])
            record.args[0]=off
            record.args[1:4]=triple(threads)
        elif op == 'memoryBarrierWithResources:count:':
            address, count = args[:2]
            require(0 < count <= 4096 and address, 'invalid compute barrier list')
            resources = self._array(address, count)
            for ptr in resources:
                kind = vm.objects.get(ptr, (None,))[0]
                require(kind in ('MTLTexture', 'MTLBuffer') and
                        vm.handle(ptr, kind)['device'] == state['device'], 'invalid compute barrier resource')
            for ptr in resources:
                self._hold(cmd, ptr)
            # The backend's encoder-wide compute barrier covers this resource subset.
            record = Record(op=21)
        elif op == 'memoryBarrierWithScope:':
            require(0 < args[0] <= 3, 'invalid compute barrier scope')
            record = Record(op=21)
        else:return NotImplemented
        records.append(record)
        if gate := getattr(vm, 'native_gate', None):
            gate.capture_encoder(cmd, state, op, token, binding_slot)
        return 0

    def _forget_render_slot(self, state, code, slot):
        gate = getattr(self.vm, 'native_gate', None)
        if gate and gate.slot_owner is state['buffers']:
            gate.bindings.buffers[slot + (31 if code == 28 else 0)] = 0

    def bind_render_buffer(self, state, op, ptr, offset, slot, native):
        """Install a validated vertex or fragment binding, replacing inline bytes."""
        code = BUFFERS[op]
        # A strided or ranged setter, or a nil bind, can bypass capture_encoder.
        self._forget_render_slot(state, code, slot)
        state['buffers'][code, slot] = ptr
        state['uniforms'].pop((code+1, slot), None)
        record = Record(code, slot, native)
        record.args[0] = offset
        state['records'].append(record)

    @staticmethod
    def bind_render_image(state, op, ptr, slot, native):
        code, kind = BINDINGS[op]
        if ptr and ptr == state.get('depthSource') and kind == 'MTLTexture':
            state['boundDepth'] = True
        state['textures' if kind == 'MTLTexture' else 'samplers'][code, slot] = ptr
        state['records'].append(Record(code, slot, native))

    def _record_draw(self, state, pipeline, indexed, primitive, first, count, instances):
        vm = self.vm
        state['draws'].append(dict(vertex=vm.metal_functions[pipeline['vertexFunction']],
                                   indexed=indexed,
                                   fragment=vm.metal_functions.get(pipeline['fragmentFunction']),
                                   primitive=primitive, start=first, count=count, instances=instances,
                                   vertexBuffer=state['buffers'].get((23, 0), 0),
                                   texture=state['textures'].get((31, 0), 0),
                                   sampler=state['samplers'].get((32, 0), 0)))

    def _record_indirect(self, state, pipeline, indexed, primitive, offset):
        functions = self.vm.metal_functions
        state['draws'].append(dict(vertex=functions[pipeline['vertexFunction']],
                                   fragment=functions.get(pipeline['fragmentFunction']),
                                   primitive=primitive, indexed=indexed, indirect=True,
                                   indirectOffset=offset))

    def retained_render_bindings(self, state, rows, selectors, tokens, payload=None):
        """Resolve only host handles after acquiring every resource in the batch."""
        vm = self.vm
        append = state['records'].append
        states = offset = 0
        for record, op, ptr in zip(rows, selectors, tokens):
            if op in BYTES:
                n = record.length
                record.data = ct.addressof(payload) + offset
                state['uniforms'][record.op, record.slot] = ct.string_at(record.data, n)
                state['buffers'].pop((record.op-1, record.slot), None)
                offset += (n+7) & -8
            elif op == INDEXED + 'instanceCount:baseVertex:baseInstance:':
                record.a = vm.metal_abi.buffers[ptr]['handle']
                pipeline = vm.objects[state['pipeline']][1]
                self._record_draw(state, pipeline, True, record.slot, 0, record.args[0], record.args[3])
            elif op == INDEXED_INDIRECT:
                record.a = vm.metal_abi.buffers[ptr]['handle']
                record.b = vm.metal_abi.buffers[record.args[3]]['handle']
                record.args[3] = 0
                pipeline = vm.objects[state['pipeline']][1]
                self._record_indirect(state, pipeline, True, record.slot, record.args[2])
            elif op in OFFSETS:
                pass  # Scalar offsets leave the live binding unchanged.
            elif op in BUFFERS:
                record.a = vm.metal_abi.buffers[ptr]['handle'] if ptr else None
                state['buffers'][record.op, record.slot] = ptr
                state['uniforms'].pop((record.op+1, record.slot), None)
            elif op in BINDINGS:
                tex = BINDINGS[op][1] == 'MTLTexture'
                if ptr:
                    record.a = vm.metal_abi.textures[ptr] if tex else vm.pipeline.native(ptr)
                    if tex and ptr == state.get('depthSource'):
                        state['boundDepth'] = True
                state['textures' if tex else 'samplers'][record.op, record.slot] = ptr
            elif op == 'setRenderPipelineState:':
                record.a = vm.pipeline.native(ptr)
                state['pipeline'] = ptr
                states += 1
            elif op == 'setDepthStencilState:':
                self._depth_state(record, ptr)
                states += 1
            elif op in RASTER_SCALARS:
                states += 1
                if record.op == 0:  # Disabled visibility without a target.
                    continue
                if record.op in (44, 50):
                    n = 3 if record.op == 44 else 4
                    packed = ct.string_at(ct.addressof(record.floats), 4*n)
                    record.floats[:n] = struct.unpack(f'<{n}f', packed)
            elif record.op == 37:
                pipeline = vm.objects[state['pipeline']][1]
                self._record_draw(state, pipeline, False, record.slot, *record.args[:3])
            else:
                stage, kind = EXTRA_STAGES[op]
                state.setdefault('extraStages', {})[stage, kind, record.slot] = (ptr, record.args[0])
                continue
            append(record)
        return states

    def _depth_state(self, record, ptr):
        values = self.vm.pipeline.depth_record(ptr) if ptr else (7, 0)
        record.op = 43 if len(values) == 2 else 55
        record.args[:len(values)] = values

    def _encode(self, cmd, state, op, args):
        vm = self.vm
        records = state['records']
        if op.startswith(('drawPrimitives:', 'drawIndexedPrimitives:')):
            typ=vm.handle(state['pipeline'],'MTLRenderPipelineState').get('topology',0)
            require(args[0]<=4 and typ in (0,(1,2,2,3,3)[args[0]]),'primitive topology mismatch')
        require(len(records) < 65536, 'too many render records')
        if op == 'setRenderPipelineState:':
            ptr = args[0]
            require(vm.handle(ptr, 'MTLRenderPipelineState')['device'] == state['device'],
                    'pipeline belongs to another device')
            self._hold(cmd, ptr)
            records.append(Record(op=22, a=vm.pipeline.native(ptr)))
            state['pipeline'] = ptr
        elif op == 'setVisibilityResultMode:offset:':
            mode, offset = args[:2]
            require(mode in (0, 1, 2), 'invalid visibility result mode')
            ptr = state.get('visibilityBuffer', 0)
            if not ptr:
                require(not mode, 'visibility result buffer required')
                if (gate := getattr(vm, 'native_gate', None)) and gate.message_index is not None:
                    gate.capture_encoder(cmd, state, op, render=True)
                return 0
            if mode:
                require(0 <= offset <= vm.handle(ptr, 'MTLBuffer')['length']-8 and offset % 8 == 0,
                        'invalid visibility result offset')
            record = Record(op=67, slot=mode)
            record.args[0] = offset if mode else 0
            records.append(record)
        elif op == 'setDepthStencilState:':
            ptr = args[0]
            if ptr:
                require(vm.handle(ptr,'MTLDepthStencilState')['device']==state['device'],'wrong depth device')
                self._hold(cmd,ptr)
            record = Record()
            self._depth_state(record, ptr)
            records.append(record)
        elif op in ('setDepthBias:slopeScale:clamp:', 'setBlendColorRed:green:blue:alpha:'):
            n = 3 if op.startswith('setDepth') else 4
            record = Record(op=44 if n == 3 else 50)
            bits = (vm.uc.reg_read(S0 + i) for i in range(n))
            record.floats[:n] = struct.unpack(f'<{n}f', struct.pack(f'<{n}I', *bits))
            records.append(record)
        elif op in ('setTriangleFillMode:', 'setDepthClipMode:'):
            require(args[0] in (0, 1), 'invalid render fill or clip mode')
            records.append(Record(op=51 if op.startswith('setTriangle') else 52, slot=args[0]))
        elif op in ('setStencilReferenceValue:', 'setStencilFrontReferenceValue:backReferenceValue:'):
            record = Record(op=54)
            back = args[0] if op == 'setStencilReferenceValue:' else args[1]
            record.args[:2] = args[0] & 0xffffffff, back & 0xffffffff
            records.append(record)
        elif op in ('memoryBarrierWithScope:afterStages:beforeStages:',
                    'memoryBarrierWithResources:count:afterStages:beforeStages:'):
            listed = op.startswith('memoryBarrierWithResources:')
            after, before = args[1 + listed:3 + listed]
            require(0 < after <= 3 and 0 < before <= 3, 'invalid render barrier stages')
            if listed:
                address, count = args[:2]
                require(address and 0 < count <= 4096, 'invalid render barrier list')
                resources = self._array(address, count)
                for ptr in resources:
                    kind = vm.objects.get(ptr, (None,))[0]
                    require(kind in ('MTLTexture', 'MTLBuffer') and
                            vm.handle(ptr, kind)['device'] == state['device'], 'invalid render barrier resource')
                for ptr in resources:
                    self._hold(cmd, ptr)
                scope = 7  # The backend's whole-encoder barrier covers the list.
            else:
                scope = args[0]
                require(0 < scope <= 7, 'invalid render barrier scope')
            record = Record(op=53)
            record.args[:3] = scope, after, before
            records.append(record)
        elif op in ('setViewport:', 'setViewports:count:', 'setScissorRect:', 'setScissorRects:count:'):
            viewport = op.startswith('setViewport')
            count = args[1] if op.endswith(':count:') else 1
            size = count * (48 if viewport else 32)
            require(1 <= count <= 16 and 0 < args[0] <= (1 << 64)-size, 'invalid viewport or scissor array')
            raw = vm.uc.mem_read(args[0], size)
            if count > 1:
                buf = (ct.c_ubyte * size).from_buffer_copy(raw)
                state['data'].append(buf)
                record = Record(op=63 if viewport else 64, data=ct.addressof(buf), length=size)
            elif viewport:
                record = Record(op=33)
                record.floats[:] = struct.unpack('<6d', raw)
            else:
                record = Record(op=34)
                record.args[:4] = struct.unpack('<4Q', raw)
            records.append(record)
        elif op in ('setCullMode:', 'setFrontFacingWinding:'):
            cull = op == 'setCullMode:'
            require(args[0] <= (2 if cull else 1), 'invalid raster state')
            records.append(Record(op=35 if cull else 36, slot=args[0]))
        elif op in STRIDED:
            # Preserve the regular slot, lifetime and copy checks. Only the
            # emitted command and its stride differ from an ordinary bind.
            basic, code = STRIDED[op]
            n = 1 if basic in OFFSETS else 2
            self._encode(cmd, state, basic, (*args[:n], args[n+1]))
            records[-1].op = code
            records[-1].args[1] = args[n]
        elif op in BYTES:
            src, n, slot = args[:3]
            require(src and 0 < n <= 4096 and slot < 31, 'invalid inline shader arguments')
            raw = bytes(vm.uc.mem_read(src, n))
            buf = ct.create_string_buffer(raw)
            state['data'].append(buf)
            records.append(Record(op=BYTES[op], slot=slot, data=ct.addressof(buf), length=n))
            state['uniforms'][BYTES[op], slot] = raw
            self._forget_render_slot(state, BYTES[op]-1, slot)
            state['buffers'].pop((BYTES[op]-1, slot), None)
        elif op in BUFFERS:
            ptr, offset, slot = args[:3]
            require(slot < 31, 'invalid buffer slot')
            native = None
            if ptr:
                desc = vm.handle(ptr, 'MTLBuffer')
                require(desc['device'] == state['device'] and offset < desc['length'],
                        'invalid buffer device or offset')
                self._hold(cmd, ptr)
                native = vm.metal_abi.buffers[ptr]['handle']
            self.bind_render_buffer(state, op, ptr, offset, slot, native)
        elif op in OFFSETS:
            offset, slot = args[:2]
            code = OFFSETS[op]
            ptr = state['buffers'].get((code - 2, slot))
            require(ptr and offset < vm.handle(ptr, 'MTLBuffer')['length'], 'invalid buffer offset')
            record = Record(op=code, slot=slot)
            record.args[0] = offset
            records.append(record)
        elif op in EXTRA_STAGES:
            # Applications may prebind the same resources for every stage.
            # A vertex/fragment pipeline cannot consume object or mesh bindings.
            # Keep independent state and lifetime. Mesh pipelines and draws
            # still fail explicitly until their execution is supported.
            stage, kind = EXTRA_STAGES[op]
            bindings = state.setdefault('extraStages', {})
            ptr, slot = args[:2]
            offset = 0
            if kind == 'offset':
                kind = 'MTLBuffer'
                offset, ptr = ptr, bindings.get((stage, kind, slot), (0, 0))[0]
                require(ptr, 'missing stage buffer')
            elif kind == 'MTLBuffer':
                offset, slot = args[1:3]
            limit = {'MTLBuffer': 31, 'MTLSamplerState': 16, 'MTLTexture': 128}[kind]
            require(0 <= slot < limit, 'bad stage binding index')
            if ptr:
                info = vm.handle(ptr, kind)
                require(info['device'] == state['device'], 'cross-device binding')
                if kind == 'MTLBuffer':
                    require(0 <= offset < info['length'], 'invalid stage buffer offset')
                self._hold(cmd, ptr)
            bindings[stage, kind, slot] = (ptr, offset)
        elif op in BINDINGS:
            ptr, slot = args[:2]
            typ = BINDINGS[op][1]
            require(slot < (128 if typ == 'MTLTexture' else self._render_sampler_limit()), 'bad render binding index')
            native = None
            if ptr:
                require(vm.handle(ptr, typ)['device'] == state['device'], 'cross-device binding')
                self._hold(cmd, ptr)
                native = vm.metal_abi.textures[ptr] if typ == 'MTLTexture' else vm.pipeline.native(ptr)
            self.bind_render_image(state, op, ptr, slot, native)
        elif op in (INDIRECT,INDEXED_INDIRECT):
            # Keep GPU-produced arguments on the GPU, including those
            # generated earlier in the same command buffer.
            indexed=op==INDEXED_INDIRECT
            if indexed:
                primitive,typ,indices,start,buf,offset=args[:6]
                desc=vm.handle(indices,'MTLBuffer')
                require(typ in (0,1) and desc['device']==state['device'] and
                        start%(2<<typ)==0 and start<desc['length'],'invalid indirect index buffer')
            else:primitive,buf,offset=args[:3]
            desc=vm.handle(buf,'MTLBuffer')
            require(primitive<=4 and desc['device']==state['device'] and offset%4==0 and
                    offset+(20 if indexed else 16)<=desc['length'],'invalid indirect arguments')
            pipeline=vm.handle(state['pipeline'],'MTLRenderPipelineState')
            self._hold(cmd,buf)
            handle=vm.metal_abi.buffers[buf]['handle']
            if indexed:
                self._hold(cmd,indices)
                record=Record(op=46,slot=primitive,a=vm.metal_abi.buffers[indices]['handle'],b=handle)
                record.args[:3]=typ,start,offset
            else:
                record=Record(op=45,slot=primitive,a=handle)
                record.args[0]=offset
            records.append(record)
            self._record_indirect(state, pipeline, indexed, primitive, offset)
            if gate := getattr(vm, 'native_gate', None):
                if indexed and cmd in self.borrowed:
                    gate.capture_encoder(cmd, state, op, render=True, resources=(buf, indices))
                else:
                    gate.capture_draw(cmd, state, op, desc['length'], indexed)
        elif op in (INDEXED,INDEXED+'instanceCount:',INDEXED+'instanceCount:baseVertex:baseInstance:',
                    'drawPrimitives:vertexStart:vertexCount:', 'drawPrimitives:vertexStart:vertexCount:instanceCount:',
                    'drawPrimitives:vertexStart:vertexCount:instanceCount:baseInstance:'):
            if op.startswith(INDEXED):
                primitive, count, typ, buf, offset = args[:5]
                desc = vm.handle(buf, 'MTLBuffer')
                require(typ in (0,1) and desc['device']==state['device'] and offset%(2<<typ)==0
                        and offset+count*(2<<typ)<=desc['length'], 'bad index buffer range')
                self._hold(cmd, buf)
                first, instances = 0, args[5] if 'instanceCount:' in op else 1
                record = Record(op=38, slot=primitive, a=vm.metal_abi.buffers[buf]['handle'])
                record.args[:4] = count, typ, offset, instances
                if 'baseVertex:' in op:
                    base,inst=struct.unpack('<qQ',vm.uc.mem_read(vm.uc.reg_read(SP),16))
                    require(-(1<<31)<=base<1<<31,'invalid base vertex')
                    record.args[4:6]=base&0xffffffff,inst
            else:
                primitive, first, count = args[:3]
                instances = args[3] if 'instanceCount:' in op else 1
                record = Record(op=37, slot=primitive)
                record.args[:3] = first, count, instances
                if 'baseInstance:' in op:record.args[3]=args[4]
            require(primitive <= 4 and first + count <= 2**24 and instances <= 2**20,
                    'unsupported primitive or draw size')
            pipeline = vm.handle(state['pipeline'], 'MTLRenderPipelineState')
            records.append(record)
            self._record_draw(state, pipeline, op.startswith(INDEXED), primitive, first, count, instances)
        elif op in STORE_ACTIONS:
            if op == 'setColorStoreAction:atIndex:':
                slot = args[1]
                require(0 <= slot < 8, 'invalid color store index')
            else:
                slot = 8 if op == 'setDepthStoreAction:' else 9
            require(slot in state.get('deferredStores', {}), 'attachment store action already specified')
            action = args[0]
            require(action in (0, 1) or (action in (2, 3) and slot in state['deferredResolves']),
                    'unsupported deferred attachment store action')
            record, index = state['deferredStores'][slot]
            record.args[index] = action
            return 0
        elif op == 'endEncoding':
            # MTLStoreActionUnknown must become concrete before submission.
            prefix = []
            for slot, (record, index) in state.get('deferredStores', {}).items():
                action = record.args[index]
                require(action != 4, 'unresolved attachment store action')
                if action in (2, 3):
                    resolve, target = state['deferredResolves'][slot]
                    prefix.append(resolve)
                    state['targets'].add(target)
            if prefix:
                require(len(records)+len(prefix) < 65536, 'too many resolve records')
                i = state['storePrefix']
                if type(records) is DrawCommands:
                    state['records'] = records = list(records)
                records[i:i] = prefix
            self._snapshot_depth(cmd, state)
            state.pop('deferredStores', None)
            state.pop('deferredResolves', None)
            records.append(Record(op=4))
            state['encoder'] = 0
        else:
            return NotImplemented
        if (gate := getattr(vm, 'native_gate', None)) and gate.message_index is not None:
            if op in BUFFERS or op in OFFSETS:
                gate.capture_encoder(cmd, state, op, ptr, slot, render=True)
            elif op in BINDINGS or op in EXTRA_STAGES or op in RASTER_RESOURCES:
                gate.capture_encoder(cmd, state, op, args[0], render=True)
            elif op in RASTER_SCALARS or op in BYTES or op.startswith('drawPrimitives:vertexStart:'):
                gate.capture_encoder(cmd, state, op, render=True)
            elif op == INDEXED + 'instanceCount:baseVertex:baseInstance:':
                gate.capture_encoder(cmd, state, op, args[3], render=True)
        return 0

    def _digest_transfer(self, direction, address, size, offset=0, cumulative=None):
        """Optional bounded diagnostic, limited to the bytes actually transferred."""
        log = self.transfer_log
        if log is not None and len(log) >= 16384:
            self.transfer_log_truncated = True
            log = None
        if log is None and cumulative is None:
            return
        digest = hashlib.sha256() if log is not None else None
        if cumulative is not None:
            cumulative.update(struct.pack('<Q', size))
        for pos in range(0, size, 1 << 20):
            # rm_contents returned a live host staging allocation retained
            # by this command. Consume its bytes in place before release.
            n = min(size-pos, 1 << 20)
            chunk = (ct.c_ubyte * n).from_address(address+offset+pos)
            if cumulative is not None:
                cumulative.update(chunk)
            if digest is not None:
                digest.update(chunk)
        if digest is not None:
            item = dict(submission=self.submissions+1, dispatches=self.completed_dispatches,
                        direction=direction, offset=offset, size=size, sha256=digest.hexdigest())
            if self.readback_capture is not None and direction == 'readback':
                self.readback_capture.add(item['sha256'], size, lambda: ct.string_at(address+offset, size))
            if self.digest_records and direction == 'readback':
                item['recordSha256'] = (record_digests(ct.string_at(address+offset, size))
                                        if record_widths(size) else {})
            log.append(item)

    def _digest_launches(self, records):
        """Describe launch geometry without serializing native addresses or inline data."""
        if len(self.dispatch_log) >= 16384:
            self.dispatch_log_truncated = True
            return
        grids, parameters = hashlib.sha256(), hashlib.sha256()
        extents, groups = hashlib.sha256(), hashlib.sha256()
        threads, bindings = hashlib.sha256(), hashlib.sha256()
        # Handles can change between processes. Assign ordinals in first-use
        # order for this submission, with zero reserved for a cleared slot.
        aliases = {}
        def ordinal(handle):
            return aliases.setdefault(handle, len(aliases)+1) if handle else 0
        functions, constants, limits = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
        source_inputs = hashlib.sha256()
        pipelines = self.vm.pipeline.launch_keys if self.vm else {}
        pipeline = None
        count = inline = invocations = unknown = indirect = 0
        runs = [] if self.grid_runs else None
        for record in state_records(records):
            op = record.op
            if op in (2, 21, 56):
                bindings.update(bytes((op,)))
            elif op in (12, 14, 15, 16, 17):
                handle = ordinal(record.a) if op in (12, 15, 16) else 0
                size = record.args[0] if op in (12, 14, 17) else 0
                bindings.update(struct.pack('<BIIQ', op, record.slot, handle, size))
            elif op == 13:
                bindings.update(struct.pack('<BII', op, record.slot, record.length))
            elif op in (18, 19, 20):
                bindings.update(struct.pack('<BI', 18, ordinal(record.a) if op == 20 else 0))
            if op in (2, 56):
                pipeline = None
            elif op == 11:
                pipeline = pipelines.get(record.a)
            elif op in (18, 19, 20):
                # For indirect grids only the byte offset and group dimensions
                # are known without forcing another synchronization.
                dimensions = record.args[:4 if op == 20 else 6]
                if runs is not None:
                    # One descriptor per consecutive sequence of identical
                    # grids. Omit a submission completely if the budget runs
                    # out. Never publish a partial dispatch sequence.
                    desc = [op, *dimensions]
                    if runs and runs[-1][1:] == desc:
                        runs[-1][0] += 1
                    elif self.grid_rows + len(runs) < GRID_RUN_LIMIT:
                        runs.append([1, *desc])
                    else:
                        runs = None
                        self.grid_rows = GRID_RUN_LIMIT
                grids.update(struct.pack('<I' + 'Q'*len(dimensions), op, *dimensions))
                extents.update(struct.pack('<IQ' if op == 20 else '<I3Q', op, *dimensions[:-3]))
                groups.update(struct.pack('<3Q', *dimensions[-3:]))
                if pipeline and pipeline[0]:
                    functions.update(pipeline[0])
                    constants.update(pipeline[1])
                    limits.update(pipeline[2])
                    if len(pipeline) < 4 or not pipeline[3]:
                        source_inputs = None
                    elif source_inputs is not None:
                        source_inputs.update(pipeline[3])
                else:
                    unknown += 1
                if op != 20:
                    invocations += direct_invocations(op, dimensions)
                    grid = dimensions[:3] if op == 18 else [dimensions[i]*dimensions[i+3] for i in range(3)]
                    # Valid backend dimensions are u32. A product fits in u64.
                    require(max(dimensions) < 1 << 32, 'invalid compute grid')
                    threads.update(struct.pack('<3Q', *grid))
                else:
                    indirect += 1
                count += 1
            elif op == 13:
                require(record.data and 0 < record.length <= 4096, 'invalid inline compute data')
                parameters.update(struct.pack('<II', record.slot, record.length))
                parameters.update(ct.string_at(record.data, record.length))
                inline += 1
        if count:
            self.dispatch_log.append(dict(submission=self.submissions+1, count=count,
                                          directInvocations=invocations, gridSha256=grids.hexdigest(),
                                          threadsSha256=None if indirect else threads.hexdigest(),
                                          bindingSha256=bindings.hexdigest(),
                                          extentSha256=extents.hexdigest(), groupSha256=groups.hexdigest(),
                                          indirectGridDispatches=indirect, unknownFunctions=unknown,
                                          functionSha256=None if unknown else functions.hexdigest(),
                                          constantSha256=None if unknown else constants.hexdigest(),
                                          limitsSha256=None if unknown else limits.hexdigest(),
                                          inlineBindings=inline, inlineSha256=parameters.hexdigest() if inline else None))
            if not unknown and source_inputs is not None:
                self.dispatch_log[-1]['sourceFunctionSha256'] = source_inputs.hexdigest()
            if self.grid_runs:
                self.dispatch_log[-1]['gridRuns'] = runs
                self.grid_rows += len(runs or ())

    def _completed_batch(self, batch):
        """Account only for work that passed the backend completion check.

        CPU-expanded ICBs have an explicit grid. A GPU-selected grid has
        no host-visible extent without an extra synchronization.
        """
        for record in state_records(batch):
            op = record.op
            if op in (18, 19):
                self.direct_invocations += direct_invocations(op, record.args)
            elif op == 20:
                self.indirect_grids += 1
            else:
                if op == 56:
                    self.completed_concurrent_encoders += 1
                elif op == 21:
                    self.completed_compute_barriers += 1
                elif op == 39:
                    self.fence_waits += 1
                elif op == 40:
                    self.fence_updates += 1
                continue
            self.completed_dispatches += 1

    def _submit(self, cmd, state):
        vm, lib = self.vm, self.vm.metal_abi.lib
        require(not getattr(vm, 'pending_graphics', None), 'previous command still scheduled')
        # A command buffer may carry completion handlers and no encoders.
        require(not state['status'] and not state['encoder'], 'invalid render commit')
        self.finish_debug_groups(state, 'command')
        # A later write cannot overtake a pending blit on the same logical
        # queue. Drain before any other queue, including recycled guest IDs.
        if self._presenting is not None and (self._present_queue is None or
                self.queues.queues.get(state['commandQueue']) is not self._present_queue):
            self.finish_present()
        for ptr, obj in self.borrowed.get(cmd, {}).items():
            require(vm.objects.get(ptr) is obj, 'unretained Metal resource released before commit')
        event_values = self._event_values(state)
        records, indirect_count = indirect_compute.expand(self, cmd, state)
        uploads, pending = vm.metal_abi.pending_uploads(self.active[cmd])
        shadows = getattr(vm.metal_abi, 'shadow_buffers', None)
        if shadows:
            vm.metal_abi.sync_shadows(self.active[cmd], True)
        overlap = (self.overlap_present and not shadows and 'queueCallbacks' not in state
                   and self._presenting is None and not uploads and not indirect_count
                   and pending_graphics.eligible(self, cmd, state))
        if self.transfer_log is not None:
            self._digest_launches(records)
            for transfer in uploads:
                if transfer.op == 5:
                    data = vm.metal.checked(lib.rm_contents(transfer.a))
                    self._digest_transfer('upload', data, transfer.args[2], transfer.args[0])
        device = vm.handle(state['device'], 'MTLDevice')
        samples = []
        with ExitStack() as stack:
            queue = self.queues.native(state['commandQueue'], device, stack)
            replay = None
            if self.compute_replay is not None:
                number = self.submissions + 1
                launch = self.dispatch_log[-1] if self.dispatch_log else None
                if launch and launch['submission'] != number:
                    launch = None
                result = self.compute_replay.select(number, launch)
                if result is not None:
                    from compute_replay import Replay
                    replay = Replay(vm, stack, device, queue, result, self.compute_replay.capture,
                                    records=self.compute_replay.records, prefixes=self.compute_replay.prefixes)
                    if not replay.prepare(records, uploads, self.compute_replay.limit):
                        replay = None
            for batch in compute_batches(records):
                packing = time.perf_counter_ns()
                runs = getattr(vm.metal_abi, 'record_runs', None)
                packed = pack_runs(batch, uploads) if runs is not None else None
                if packed is None:
                    raw = pack_records(batch, uploads)
                    profile = getattr(vm.metal_abi, 'record_profiled', None)
                    args = (queue, raw, len(raw))
                else:
                    raw, lengths = packed
                    profile = runs
                    args = (queue, raw, len(raw), lengths)
                started = time.perf_counter_ns()
                grouped = None
                if profile is not None:
                    grouped = (ct.c_uint64 * 2)()
                    cb = vm.metal.checked(profile(*args, grouped))
                else:
                    cb = vm.metal.checked(lib.rm_record(*args))
                handoff = None
                try:
                    recorded = time.perf_counter_ns()
                    vm.metal.checked(commit_for_wait(lib, cb))
                    committed = time.perf_counter_ns()
                    self.pack_ns += started - packing
                    self.record_ns += recorded - started
                    self.commit_ns += committed - recorded
                    saved = len(batch) + len(uploads) - len(raw) if packed is not None else 0
                    if overlap and batch is records:
                        vm.metal.checked(lib.rm_wait(cb, True))
                        require(lib.rm_status(cb) in (3, 4), 'GPU command was not scheduled')
                        handoff = pending_graphics.Submission(
                            self, cmd, state, cb, started, committed, saved, grouped)
                        vm.pending_graphics = handoff
                        state['status'] = 3
                        if state['present']:
                            self._present(state['present'], state)
                        return vm.callbacks.handlers(cmd, state.pop('scheduled', []))
                    if (batch is records and records is state['records'] and records and not uploads
                            and not shadows and not indirect_count
                            and (peers := submission_wait.eligible(self, cmd, state, cb))):
                        handoff = submission_wait.Wait(self, cmd, state, cb, batch, started, committed,
                                                       saved, grouped, event_values, peers)
                        return 0
                    waiting = committed
                    if self._presenting is not None and self.overlap_present:
                        # This command is in flight. Copy the previous drawable
                        # before adding any of this batch's completion counters.
                        # A failed observer must still wait out the new command.
                        copied = self._presenting[0].get('readback', True)
                        try:
                            self.finish_present()
                        except BaseException:
                            vm.metal.checked(lib.rm_wait(cb, False))
                            raise
                        self.readback_after_submit += int(copied)
                        waiting = time.perf_counter_ns()
                    completed = self._wait_batch(cb, samples)
                finally:
                    if handoff is None:
                        vm.metal.destroy(cb)
                self._retire_batch(batch, started, completed - waiting, saved, grouped)
                if uploads:
                    vm.metal_abi.uploaded_bytes += sum(r.args[2] for r in uploads if r.op == 5)
                    for entry in pending:
                        entry['dirty'].clear()
                    uploads = []
            if replay is not None:
                replay.finish(compute_batches(records))
        if shadows:
            vm.metal_abi.sync_shadows(self.active[cmd], False)
        return self._complete(cmd, state, samples, event_values, records, indirect_count)

    def _retire_batch(self, batch, started, wait, saved, grouped):
        self.packed_draw_savings += saved
        if grouped is not None:
            self.multi_draws += grouped[0]
            self.multi_calls += grouped[1]
        self.vulkan_submissions += 1
        elapsed = (time.perf_counter_ns() - started) * 1e-9
        self.wait_ns += wait
        self.backend_seconds += elapsed
        self.longest_batch_seconds = max(self.longest_batch_seconds, elapsed)
        self._completed_batch(batch)

    def _wait_batch(self, cb, samples):
        vm = self.vm
        vm.metal.checked(vm.metal_abi.lib.rm_wait(cb, False))
        completed = time.perf_counter_ns()
        self._batch_times(cb, samples)
        return completed

    def _batch_times(self, cb, samples):
        vm, lib = self.vm, self.vm.metal_abi.lib
        require(lib.rm_status(cb) == 4, 'GPU command did not complete')
        if vm.metal_abi.command_times is not None:
            times = (ct.c_uint64 * 4)()
            vm.metal.checked(vm.metal_abi.command_times(cb, times))
            samples.append(tuple(times))
            if 0 < times[2] <= times[3]:
                self.gpu_nanoseconds += times[3] - times[2]
                self.gpu_timed_batches += 1

    def _complete(self, cmd, state, samples, event_values, records, indirect_count, *, resume=None):
        vm, lib = self.vm, self.vm.metal_abi.lib
        # Join a previous offscreen transfer before advancing the observer's
        # scene counters. Its immutable copy can run during this GPU batch.
        if self._presenting is not None and not state.get('displayed'):
            self.finish_present()
        # Only publish values after every batch has completed successfully.
        for ptr, value in event_values.items():
            info = self._event_info(ptr)
            if ptr in self.shared_events:
                shared_event.publish(self, ptr, info, value)
            else:
                info['completed'] = value
        for _, _, signal in state.get('events', ()):
            if signal:
                self.event_signals += 1
            else:
                self.event_waits += 1
        downloads = state.get('downloads', ())
        texture_downloads = state.get('textureDownloads')
        if texture_downloads:
            vm.metal_abi.synchronized_textures += len(texture_downloads)
            vm.metal_abi.texture_downloaded_bytes += sum(texture_downloads)
        vm.metal_abi.synchronized_buffers += len(downloads)
        vm.metal_abi.downloaded_bytes += sum(size for _, size in downloads)
        if self.readback_hash is not None and downloads:
            # Hash the final visible value of each synchronized staging
            # allocation once per command buffer, in first-use order. The
            # active command still owns every allocation at this point.
            for ptr, size in dict(downloads).items():
                entry = vm.metal_abi.buffers[ptr]
                require(size <= entry['size'], 'invalid managed readback size')
                data = vm.metal.checked(lib.rm_contents(entry['staging']))
                self._digest_transfer('readback', data, size, cumulative=self.readback_hash)
                self.hashed_buffers += 1
        state['times'] = command_interval(samples)
        state['status'] = 4
        self.submissions+=1
        self.indirect_dispatches+=indirect_count
        self.completed_draws+=len(state['draws'])
        self._remember_drawable_writes(state)
        if self.on_complete:
            self.on_complete(state)
        if state['present'] and not state.get('displayed'):
            self._present(state['present'],state)
        self._cancel(cmd)
        vm.trace.append('Metal GPU completed %d records, %d guest draws' %
                        (len(records), len(state['draws'])))
        blocks = state.pop('scheduled', []) + state.pop('completed', [])
        if 'queueCallbacks' in state:
            if blocks:
                state['queueCallbacks'].append((cmd, blocks))
            return 0
        if resume is not None:
            return vm.callbacks.handlers(cmd, blocks, resume=resume)
        return vm.callbacks.handlers(cmd, blocks)

    @staticmethod
    def _target_clear(records, target):
        # Only color resolves for this pass can supply the drawable.
        resolved = set()
        for r in state_records(records):
            if r.op == 57 and r.a == target and r.slot < 8:
                resolved.add(r.slot)
            if r.op in (3, 47):
                if r.a == target or (r.slot if r.op == 47 else 0) in resolved:
                    return list(r.floats[:4])
                if r.op == 3:
                    resolved.clear()
        return None

    def _remember_drawable_writes(self, state):
        # A scheduled handler on a later, empty command may present the
        # previously completed drawable on the same live queue. Keep no
        # command handles or guest pointers beyond the drawable's lifetime.
        if not state.get('targets') or not self.drawables:
            return
        queue = self.queues.queues.get(state.get('commandQueue'))
        for current in self.drawables.values():
            if current['texture'] in state['targets']:
                current.pop('fresh', None)
                current['writer'] = queue if not state.get('displayed') else None

    def _present(self,drawable,state):
        vm=self.vm
        if self._presenting is not None:
            self.finish_present()
        records=state['records']
        display = vm.handle(drawable, DRAWABLE)
        target = display['texture']
        pending = getattr(vm, 'pending_graphics', None)
        scheduled = state['status'] == 3 and pending is not None and pending.state is state
        current = self.drawables.get(display.get('view'))
        owner = self.queues.queues.get(state.get('commandQueue'))
        prior = (not len(records) and state['status'] == 4 and owner is not None and current is not None
                 and current['drawable'] == drawable and current['texture'] == target
                 and current.get('writer') is owner)
        require((state['status']==4 or scheduled) and (target in state['targets'] or prior)
                and not state.get('displayed'), 'drawable is not a completed target')
        if current and current['texture'] == target:
            current.pop('writer', None)
            current.pop('fresh', None)
        deferred = self.overlap_present or self.readback_executor is not None
        queue = self.queues.queues.get(state.get('commandQueue')) if deferred else None
        if queue is not None and (not queue.handle or queue.limit < 2):
            queue = None
        require(not scheduled or queue is not None, 'scheduled drawable needs its producer queue')
        state['displayed']=True
        desc = vm.handle(target, 'MTLTexture')
        passes = []
        previous = None
        for r in state_records(records):
            if r.op == 3:
                passes.append(dict(color=bool(r.a or previous == 47), depth=bool(r.b)))
            previous = r.op
        frame = dict(width=desc['width'], height=desc['height'], pixelFormat=desc['pixelFormat'],
                     draws=state['draws'], records=len(records), status=state['status'],
                     presented=self.presented + 1, passes=passes,
                     clearColor=self._target_clear(records, vm.metal_abi.textures[target]))
        view = display.get('view', 0)
        duration = state.get('minimumDuration', 0)
        if duration and view in self.last_present_times:
            wait = self.last_present_times[view] + duration - time.monotonic()
            if wait > 0:
                time.sleep(wait)
        if self.present_gpu:
            output = self.present_gpu(vm, desc, vm.metal_abi.textures[target])
            if output is not None:
                frame['swapchain'], frame['readback'] = output
                require(type(frame['readback']) is bool, 'invalid readback policy')
        raw = None
        if frame.get('readback', True):
            start = time.perf_counter_ns()
            raw = vm.metal_abi.blit_readback(target, reuse=True, executor=self.readback_executor,
                                             defer_copy=self.overlap_present, queue=queue.handle if queue else None)
            self.readback_ns += time.perf_counter_ns() - start
        if deferred:
            self._presenting = frame, view
            self._present_queue = queue
        else:
            self._publish_present(frame, view, raw)
        return 0

    def finish_present(self):
        if self._presenting is None:
            return
        require(not getattr(self.vm, 'pending_graphics', None), 'unfinished drawable command')
        frame, view = self._presenting
        self._presenting = None
        self._present_queue = None
        if not frame.get('readback', True):
            self._publish_present(frame, view, None)
            return
        started = time.perf_counter_ns()
        raw, elapsed = self.vm.metal_abi.finish_download()
        waited = time.perf_counter_ns() - started
        self.readback_ns += waited
        self.readback_wait_ns += waited
        self.readback_copy_ns += elapsed
        self.readback_frames += 1
        self._publish_present(frame, view, raw)

    @staticmethod
    def _sdr_preview(raw):
        # CAMetalLayer with extended sRGB carries linear RGBA half floats.
        # Preserve the floating-point GPU resource and convert only host previews.
        import numpy as np
        values = np.frombuffer(raw, dtype='<f2').reshape(-1, 4).astype(np.float32)
        np.nan_to_num(values, copy=False, nan=0., posinf=1., neginf=0.)
        np.clip(values, 0., 1., out=values)
        rgb = values[:, :3]
        rgb[:] = np.where(rgb <= 0.0031308, 12.92*rgb, 1.055*rgb**(1./2.4)-0.055)
        return np.rint(values*255).astype(np.uint8)[:, [2, 1, 0, 3]].tobytes()

    @staticmethod
    def _packed_preview(raw, pixel):
        # Match the UNORM-to-UNORM swapchain blit, including two-bit alpha.
        import numpy as np
        words = np.frombuffer(raw, dtype='<u4')
        out = np.empty((len(words), 4), dtype=np.uint8)
        for i, shift in enumerate((20, 10, 0) if pixel == 90 else (0, 10, 20)):
            out[:, i] = (((words >> shift) & 1023) * 255 + 511) // 1023
        out[:, 3] = (words >> 30) * 85
        return out.tobytes()

    def _publish_present(self, frame, view, raw):
        vm = self.vm
        if frame.get('readback', True):
            if frame.get('pixelFormat') == 115:
                require(len(raw) == frame['width'] * frame['height'] * 8, 'incomplete RGBA16Float drawable')
                raw = self._sdr_preview(raw)
                frame['previewFormat'] = 'BGRA8-sRGB'
            elif frame.get('pixelFormat') in (90, 94):
                require(len(raw) == frame['width'] * frame['height'] * 4, 'incomplete packed drawable')
                raw = self._packed_preview(raw, frame['pixelFormat'])
                frame['previewFormat'] = 'BGRA8'
            require(vm.metal_abi.blit_status == 4 and len(raw) == frame['width'] * frame['height'] * 4,
                    'incomplete drawable')
            frame['blitStatus'] = 4
        else:
            require(raw is None and frame.get('swapchain'), 'unpresented drawable')
        self.frame, self.last, self.last_view = raw, frame, view
        self.presented += 1
        now = self.latest_present_time = self.last_present_times[view] = time.monotonic()
        if self.presented == 1:
            self.first_present_time = now
        frame['status'] = 4
        vm.trace.append('CAMetalDrawable presented %dx%d' % (frame['width'], frame['height']))
        if self.on_present:
            self.on_present(self.last, raw)

    def send(self, p, op, args):
        obj = self.vm.objects.get(p)
        if not obj:
            return NotImplemented
        kind, value = obj[0], obj[1]
        if kind in (ENC, COMPUTE, PARALLEL) and isinstance(value, int) and op not in (
                'retain', 'release', 'autorelease', 'class', 'retainCount'):
            state = self.vm.handle(value, CMD)
            if op == 'device':
                return state['device']
            if kind == COMPUTE and op == 'dispatchType':
                return int(p in self.concurrent_encoders)
            if kind == ENC and 'openChildren' in state:
                active = state['openChildren']
                require(p in active, 'parallel child no longer active')
                state = active[p]
                if op == 'endEncoding':
                    self.finish_debug_groups(state, 'encoder')
                    state['encoder'] = 0
                    del active[p]
                    return 0
                require(op not in STORE_ACTIONS, 'set store actions on the parallel encoder')
            require(state['encoder'] == p, 'render encoder no longer active')
            if kind == PARALLEL:
                return self._parallel(value, state, op, args)
            if op in (PASS_FENCES if kind == COMPUTE else RENDER_FENCES):
                return self.encode_fence(value, state, op, args)
            if op in ENCODER_MARKERS:
                return self.debug_marker(state, op, args)
            if op == 'endEncoding':
                self.finish_debug_groups(state, 'encoder')
            if op in BINDING_RANGES:
                return self._range(value, state, op, args, kind == COMPUTE)
            if kind==COMPUTE:return self._compute(value,state,op,args)
            return self._encode(value, state, op, args)
        if kind == 'MTLDevice' and op in ('newCommandQueue', command_queue.NEW):
            limit = args[0] if op == command_queue.NEW else command_queue.DEFAULT_COUNT
            return self.queues.create(p, limit)
        if kind == 'MTLDevice' and op in ('newEvent', 'newSharedEvent'):
            return self._new_event(p, value, op == 'newSharedEvent')
        if kind == 'MTLDevice' and op == 'newFence':
            return self._new_fence(p, value)
        if kind in (EVENT, FENCE, shared_event.SHARED) and op == 'device':
            return value['device']
        if kind == shared_event.SHARED:
            return shared_event.message(self, p, value, op, args)
        if kind == shared_event.LISTENER or (kind == 'Class' and value == shared_event.LISTENER):
            return shared_event.listener(self.vm, p, kind, value, op, args)
        if kind in (indirect_compute.COMMAND, indirect_compute.ICB, 'MTLDevice'):
            reply = indirect_compute.message(self.vm, p, kind, value, op, args)
            if reply is not NotImplemented:
                return reply
        if kind=='CAMetalLayer' and op=='nextDrawable':
            if 'drawableSize' not in value:return 0
            previous = self.drawables.get(p)
            ptr = self._current(p, dict(value, colorPixelFormat=value.get('pixelFormat', 80)), 'currentDrawable')
            if ptr and self.drawables[p] is not previous:
                self.drawables[p]['fresh'] = True
            return ptr
        if (op in ('currentDrawable', 'currentRenderPassDescriptor', 'multisampleColorTexture',
                   'depthStencilTexture', 'releaseDrawables') and self.vm.objc.inherits(kind, 'MTKView')):
            if op == 'releaseDrawables':
                if p in self.drawables:
                    self._discard(p)
                return 0
            return self._current(p, value, op)
        if kind == DRAWABLE and op == 'texture':
            return value['texture']
        if kind==DRAWABLE and op=='present' and self.vm.callbacks.metal_stack:
            _,cmd,_=self.vm.callbacks.metal_stack[-1]
            state = self.vm.handle(cmd, CMD)
            current = self.drawables.get(value.get('view'))
            # A window may acquire a drawable and release it by presenting
            # from an empty callback before its first write. Reading
            # the texture handle alone produces no pixels. Never expose
            # uninitialized memory or count this as a rendered frame.
            if (current and current['drawable'] == p and current.get('fresh')
                    and not self.vm.handle(value['texture'], 'MTLTexture').get('_cpuWritten')
                    and current['texture'] == value['texture'] and not current.get('writer')
                    and state['status'] == 4 and not state['targets'] and not len(state['records'])
                    and not state.get('displayed') and self.queues.queues.get(state['commandQueue'])):
                state['displayed'] = True
                self.unwritten_drawables += 1
                self._discard(value['view'])
                return 0
            return self._present(p, state)
        if kind == 'MTLCommandQueue':
            if op == 'device':
                return value
            if op in ('commandBuffer', command_queue.BORROWED, command_queue.CONFIGURED):
                return self.queues.buffer(p, op, args)
        if kind == 'Class' and value == PASS and op in ('renderPassDescriptor','new'):
            ptr = self._pass(self.vm.objc.alloc_instance(p))
            return self.vm.autorelease(ptr) if op=='renderPassDescriptor' else ptr
        if kind == 'Class' and value in (COLOR, DEPTH, STENCIL) and op == 'new':
            p = self.vm.objc.alloc_instance(p)
            kind, value, op = value, None, 'init'
        if kind in (COLOR, DEPTH, STENCIL) and op == 'init' and value is None:
            self.vm.objects[p][1] = self._attachment_defaults(kind)
            return p
        if kind == PASS and op == 'init' and not value:
            return self._pass(p)
        if kind == PASS and value and op == 'setDefaultRasterSampleCount:':
            require(0 <= args[0] < 1 << 32, 'invalid default raster sample count')
            value['defaultRasterSampleCount'] = args[0]
            if gate := getattr(self.vm, 'native_gate', None):
                gate.capture_pass(p, op)
            return 0
        if kind == PASS and value and op in ('renderTargetWidth', 'renderTargetHeight', 'defaultRasterSampleCount'):
            return value.get(op, 0)
        if kind == PASS and value and op in ('setRenderTargetWidth:', 'setRenderTargetHeight:'):
            require(0 <= args[0] <= 8192, 'invalid render target extent')
            value[op[3].lower()+op[4:-1]] = args[0]
            if gate := getattr(self.vm, 'native_gate', None):
                gate.capture_pass(p, op)
            return 0
        if kind == PASS and value and op in ('setVisibilityResultBuffer:', 'visibilityResultBuffer'):
            old = value.get('visibilityResultBuffer', 0)
            if op == 'visibilityResultBuffer':
                return old
            ptr = args[0]
            if ptr != old:
                if ptr:
                    self.vm.handle(ptr, 'MTLBuffer')
                    self.vm.ref(ptr, 1)
                if gate := getattr(self.vm, 'native_gate', None):
                    gate.invalidate_pass(p)
                value['visibilityResultBuffer'] = ptr
                self._pass_dependencies(p, value)
                if old:
                    self.vm.ref(old, -1)
            if gate := getattr(self.vm, 'native_gate', None):
                gate.capture_pass(p, op)
            return 0
        if kind == PASS and value and op in ('copy', 'copyWithZone:'):
            return self._pass(self.vm.objc.alloc_instance(self.vm.objc.cls(PASS)), value)
        if kind in (COLOR, DEPTH, STENCIL) and value and op in ('copy', 'copyWithZone:'):
            return self._attachment_copy(kind, p)
        if kind == PASS and value and op == 'renderTargetArrayLength':
            return value.get('renderTargetArrayLength', 1)
        if kind == PASS and value and op == 'setRenderTargetArrayLength:':
            require(0 <= args[0] < 1 << 32, 'invalid render target array length')
            value['renderTargetArrayLength'] = args[0]
            if gate := getattr(self.vm, 'native_gate', None):
                gate.capture_pass(p, op)
            return 0
        if kind == PASS and value and op in ('colorAttachments','depthAttachment','stencilAttachment') and op in value:
            if gate := getattr(self.vm, 'native_gate', None):
                if not gate.capture_pass(p, op) and op != 'colorAttachments':
                    gate.capture_attachment(p, op, value[op])
            return value[op]
        if kind == PASS and value and op in ('setDepthAttachment:', 'setStencilAttachment:'):
            key = 'depthAttachment' if op == 'setDepthAttachment:' else 'stencilAttachment'
            old = value[key]
            if gate := getattr(self.vm, 'native_gate', None):
                gate.invalidate_pass(p)
            value[key] = self._attachment_copy(DEPTH if key == 'depthAttachment' else STENCIL, args[0])
            self._pass_dependencies(p, value)
            self.vm.ref(old, -1)
            return 0
        if kind == COLOR + 'Array' and op in ('objectAtIndexedSubscript:', 'setObject:atIndexedSubscript:'):
            assign = op.startswith('set')
            index = args[1] if assign else args[0]
            require(0 <= index < 8, 'invalid render attachment')
            old = value[index] if index < len(value) else 0
            gate = getattr(self.vm, 'native_gate', None)
            if not assign and old:
                if gate:
                    gate.capture_pass(p, op)
                return old
            if gate:
                gate.invalidate_pass(p)
            # Copy before replacement, even on self-assignment. A nil
            # assignment resets the slot without materializing its defaults.
            source = args[0] if assign else 0
            child = 0 if assign and not source else self._attachment_copy(COLOR, source)
            if index >= len(value):
                gaps = index + 1 - len(value)
                value.extend([0] * gaps)
                self.lazy_color_slots += gaps - int(bool(child))
            elif old and not child:
                self.lazy_color_slots += 1
            value[index] = child
            self.vm.objc.owned_arrays[p] = tuple(item for item in value if item)
            if old:
                self.vm.ref(old, -1)
            self.color_materializations += not assign
            if gate and not assign:
                gate.capture_pass(p, op)
            return 0 if assign else child
        if kind in (COLOR,DEPTH,STENCIL):
            if op in ('copy', 'copyWithZone:'):
                return self._attachment_copy(kind, p)
            if op in ('level', 'slice', 'depthPlane', 'resolveLevel', 'resolveSlice',
                      'resolveDepthPlane', 'resolveTexture'):
                return value.get(op, 0)
            if kind == DEPTH and op in ('setDepthResolveFilter:', 'depthResolveFilter'):
                if op == 'depthResolveFilter':
                    return value.get(op, 0)
                require(args[0] in (0, 1, 2), 'invalid depth resolve filter')
                value['depthResolveFilter'] = args[0]
                return 0
            if kind == STENCIL and op in ('setStencilResolveFilter:', 'stencilResolveFilter'):
                require(op == 'stencilResolveFilter' or not args[0], 'only sample zero stencil resolve is available')
                return 0
            if op in ('setLevel:', 'setSlice:', 'setDepthPlane:', 'setResolveLevel:',
                      'setResolveSlice:', 'setResolveDepthPlane:'):
                field = op[3].lower() + op[4:-1]
                if field in ('depthPlane', 'resolveDepthPlane'):
                    require(args[0] == 0 or (field == 'depthPlane' and kind == COLOR and 0 < args[0] < 1 << 32),
                            'invalid 3D attachment plane')
                value[field] = args[0]
                if gate := getattr(self.vm, 'native_gate', None):
                    gate.capture_attachment(p, op, p)
                return 0
            if kind==COLOR and op=='clearColor':return self.vm.kit._return_doubles(*value[op])
            if kind==DEPTH and op=='clearDepth':return self.vm.kit._return_doubles(value[op])
            if kind==STENCIL and op=='clearStencil':return value[op]
            if kind==STENCIL and op=='setClearStencil:':
                value['clearStencil']=args[0]&255
                return 0
            if op in ('setTexture:', 'setResolveTexture:'):
                vm = self.vm
                if args[0]:
                    vm.handle(args[0], 'MTLTexture')
                key = 'texture' if op == 'setTexture:' else 'resolveTexture'
                old = value.get(key, 0)
                if old == args[0]:
                    self.unchanged_textures += 1
                else:
                    # The other texture stays held, including two references
                    # to one texture when the color and resolve targets agree.
                    if args[0]:
                        vm.ref(args[0], 1)
                    if gate := getattr(vm, 'native_gate', None):
                        gate.invalidate_pass(p)
                    value[key] = args[0]
                    first, second = value.get('texture', 0), value.get('resolveTexture', 0)
                    if first or second:
                        vm.objc.owned_arrays[p] = (first, second) if first and second else (first or second,)
                    else:
                        vm.objc.owned_arrays.pop(p, None)
                    if old:
                        vm.ref(old, -1)
                if gate := getattr(vm, 'native_gate', None):
                    gate.capture_attachment(p, op, p)
                return 0
            if kind == DEPTH and op == 'setClearDepth:':
                value['clearDepth'] = self.vm.kit._doubles(1)[0]
                return 0
            if kind == COLOR and op == 'setClearColor:':
                # MTLClearColor is four doubles passed as a homogeneous aggregate.
                bits = [self.vm.uc.reg_read(D0 + i) for i in range(4)]
                value['clearColor'] = struct.unpack('<4d', struct.pack('<4Q', *bits))
                return 0
            if op in ('setLoadAction:', 'setStoreAction:'):
                if gate := getattr(self.vm, 'native_gate', None):
                    gate.invalidate_pass(p)
                value['loadAction' if op == 'setLoadAction:' else 'storeAction'] = args[0]
                if gate := getattr(self.vm, 'native_gate', None):
                    gate.capture_attachment(p, op, p)
                return 0
            if op in ('texture', 'loadAction', 'storeAction'):
                if op == 'texture' and (gate := getattr(self.vm, 'native_gate', None)):
                    gate.capture_attachment(p, op, p)
                return value[op]
        if kind == CMD and 'records' in value:
            if op in DEBUG_GROUPS:
                return self.debug_marker(value, op, args, encoder=False)
            if op in ('device', 'commandQueue'):
                return value[op]
            if op == 'retainedReferences':
                return value['retainedReferences']
            if op == 'errorOptions':
                return 0
            if op in ('encodeSignalEvent:value:', 'encodeWaitForEvent:value:'):
                return self._encode_event(p, value, *args[:2], op == 'encodeSignalEvent:value:')
            if op in ('computeCommandEncoder', 'computeCommandEncoderWithDispatchType:',
                      'computeCommandEncoderWithDescriptor:'):
                require(not value['status'] and not value['encoder'], 'active command encoder')
                if op == 'computeCommandEncoderWithDescriptor:' and args[0]:
                    desc = self.vm.handle(args[0], 'MTLComputePassDescriptor')
                    require(desc is not None, 'uninitialized compute pass descriptor')
                    mode = desc['dispatchType']
                else:
                    mode = 0 if op == 'computeCommandEncoder' else args[0]
                require(mode in (0, 1), 'invalid compute dispatch type')
                value['records'].append(Record(op=56 if mode else 2))
                value['pipeline']=0
                value['buffers'].clear()
                value['computeBindings']={}
                value['indirectUnsupportedBindings']=False
                value['encoder']=self.make_encoder(COMPUTE,p)
                if mode:
                    self.concurrent_encoders.add(value['encoder'])
                return value['encoder']
            if op in ('addScheduledHandler:','addCompletedHandler:'):
                require(not value['status'] and args[0],'invalid command handler')
                block,result=self.vm.callbacks.copy_block(args[0])
                value.setdefault('scheduled' if op=='addScheduledHandler:' else 'completed',[]).append(block)
                return result
            if op=='waitUntilScheduled':
                require(value['status'] in (3,4),'GPU command not scheduled')
                return 0
            if op == 'parallelRenderCommandEncoderWithDescriptor:':
                return self._begin(p, value, args[0], parallel=True)
            if op == 'renderCommandEncoderWithDescriptor:':
                return self._begin(p, value, args[0])
            if op in ('presentDrawable:', 'presentDrawable:afterMinimumDuration:'):
                duration = self.vm.kit._doubles(1)[0] if op.endswith('Duration:') else 0
                require(math.isfinite(duration) and 0 <= duration <= 1, 'unsupported minimum duration')
                target = self.vm.handle(args[0], DRAWABLE)['texture']
                require(not value['present'] and not value['status'] and not value['encoder']
                        and target in value['targets'], 'drawable is not a completed target')
                self._hold(p, args[0])
                value['present'] = args[0]
                value['minimumDuration'] = duration
                return 0
            if op == 'enqueue':
                return self.queues.enqueue(p, value)
            if op == 'commit':
                return self.queues.commit(p, value)
            if op in COMMAND_TIMES:
                times = value.get('times', (0, 0, 0, 0))
                return self.vm.kit._return_doubles(times[COMMAND_TIMES.index(op)] * 1e-9)
            if op == 'waitUntilCompleted':
                require(value['status'] == 4, 'GPU command incomplete')
                return 0
            if op == 'error':
                # Backend errors currently stop the guest synchronously.
                # A command that reached completion has no NSError attached.
                return value.get('error', 0)
            if op == 'status':
                return value['status'] or int(value.get('enqueued', False))
        return NotImplemented

    def _invoke(self, pc, renderer, cmd, rpd):
        # vm.call starts on the lab's fixed guest stack. Save any live Swift
        # frames (including the Darwin red zone) when invoked after LC_MAIN.
        from runtime import STACK
        vm, uc = self.vm, self.vm.uc
        sp, top = uc.reg_read(SP), STACK + 0x200000
        low = max(STACK, sp - 128)
        stack = bytes(uc.mem_read(low, top - low)) if STACK <= sp < top else None
        context, status = uc.context_save(), vm.exit_status
        try:
            uc.reg_write(SELF, renderer)
            return vm.call(pc, cmd, rpd)
        finally:
            uc.context_restore(context)
            if stack:
                uc.mem_write(low, stack)
            vm.exit_status = status

    def render_title(self, renderer, width, height):
        """Call the original Swift method and read the submitted BGRA target."""
        vm = self.vm
        self.last = {}
        require(0 < width <= 4096 and 0 < height <= 4096, 'invalid render dimensions')
        cls = vm.image.symbols[RENDERER + 'N']
        require(vm.abi.get(renderer) == cls, 'expected a live WorldRenderer')
        fields = vm.objc.records[cls].ivars
        device = vm.abi.get(renderer + fields['device'].offset)
        vm.handle(device, 'MTLDevice')
        pc = vm.image.symbols[TITLE]
        with ExitStack() as stack:
            def own(ptr):
                stack.callback(vm.ref, ptr, -1)
                return ptr

            pool = vm.service('objc_autoreleasePoolPush', *([0] * 8))
            stack.callback(vm.service, 'objc_autoreleasePoolPop', pool, *([0] * 7))
            descriptor = own(vm.obj('MTLTextureDescriptor', dict(pixelFormat=80, width=width,
                             height=height, usage=5, mipmapLevelCount=1, storageMode=0)))
            target = own(vm.metal_abi.send(device, 'newTextureWithDescriptor:', (descriptor,)))
            color = own(vm.obj(COLOR, dict(texture=target, clearColor=(0., 0., 0., 0.),
                                           loadAction=0, storeAction=1)))
            colors = own(vm.obj(COLOR + 'Array', [color]))
            rpd = own(vm.obj(PASS, dict(colorAttachments=colors)))
            cmd = own(self._command(device))
            stack.callback(self._cancel, cmd)
            encoder = own(self._invoke(pc, renderer, cmd, rpd))
            require(vm.handle(encoder, ENC) == cmd, 'guest returned an unrelated encoder')
            self.send(encoder, 'endEncoding', ())
            self.send(cmd, 'commit', ())
            self.send(cmd, 'waitUntilCompleted', ())
            state = vm.handle(cmd, CMD)
            raw = vm.metal_abi.blit_readback(target)
            require(len(raw) == width * height * 4, 'invalid GPU readback')
            self.last = dict(function=hex(pc), width=width, height=height, draws=state['draws'],
                             records=len(state['records']), status=state['status'],
                             blitStatus=vm.metal_abi.blit_status,
                             clearColor=list(state['records'][0].floats[:4]))
            return raw

    def _cancel(self, cmd):
        self.queues.finish(cmd)
        borrowed = self.borrowed.pop(cmd, ())
        for ptr in self.active.pop(cmd, ()):
            if ptr not in borrowed:
                self.vm.ref(ptr, -1)
