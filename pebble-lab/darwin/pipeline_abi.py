"""Objective-C Metal descriptors → ReverseMolten states for Pebble's ARM64 guest.

The device, shader and state handles stay in the host process. Immutable depth
state is encoded at render-pass begin by RMRecord, not an RMHandle of its own.
"""
from collections import OrderedDict
import ctypes as ct
import hashlib
import json
import struct

from image import require

P, U = ct.c_void_p, ct.c_uint32


COLOR_FIELDS = [
    ('pixel', U), ('blend', U), ('srcRGB', U), ('dstRGB', U), ('opRGB', U),
    ('srcAlpha', U), ('dstAlpha', U), ('opAlpha', U),
]


class ColorAttachment(ct.Structure):
    """RMColorAttachment from include/ReverseMolten/API.hpp."""
    _fields_ = COLOR_FIELDS + [('writeMask', U)]


class Graphics(ct.Structure):
    """RMGraphics from include/ReverseMolten/API.hpp."""
    _fields_ = COLOR_FIELDS + [
        ('attributes', (U * 3) * 31), ('layouts', (U * 3) * 31),
    ]


VERTEX = 'MTLVertexDescriptor'
PIPELINE = 'MTLRenderPipelineDescriptor'
COMPUTE = 'MTLComputePipelineDescriptor'
DEPTH = 'MTLDepthStencilDescriptor'
FACE = 'MTLStencilDescriptor'
FACE_KEYS = ('frontFaceStencil', 'backFaceStencil')
STENCIL_OPS = ('stencilCompareFunction', 'stencilFailureOperation',
               'depthFailureOperation', 'depthStencilPassOperation')
SAMPLER = 'MTLSamplerDescriptor'
BUFFER_SLOT = 'MTLPipelineBufferDescriptor'
COLOR = 'MTLRenderPipelineColorAttachmentDescriptor'
ATTR = 'MTLVertexAttributeDescriptor'
LAYOUT = 'MTLVertexBufferLayoutDescriptor'

FACTORIES = {
    'vertexDescriptor': VERTEX,
    'functionDescriptor': 'MTLFunctionDescriptor',
    'argumentDescriptor': 'MTLArgumentDescriptor',
    'computePassDescriptor': 'MTLComputePassDescriptor',
    'blitPassDescriptor': 'MTLBlitPassDescriptor',
}
DEFAULTS = {
    'MTLComputePassDescriptor': dict(dispatchType=0),
    'MTLBlitPassDescriptor': {},
    'MTLArgumentDescriptor': dict(index=0, dataType=0, access=0, arrayLength=1, textureType=2,
                                  constantBlockAlignment=0),
    'MTLCommandBufferDescriptor': dict(retainedReferences=1, errorOptions=0),
    'MTLFunctionDescriptor': dict(name=0, specializedName=0, constantValues=0, options=0),
    'MTLIntersectionFunctionDescriptor': dict(name=0, specializedName=0, constantValues=0, options=0),
    'MTLIndirectCommandBufferDescriptor': dict(commandTypes=0, inheritBuffers=0,
                                             inheritPipelineState=0, maxKernelBufferBindCount=0),
    'MTLStageInputOutputDescriptor':dict(indexType=0,indexBufferIndex=0),
    BUFFER_SLOT: dict(mutability=0),
    COMPUTE: dict(computeFunction=0,label=0,maxCallStackDepth=1,threadGroupSizeIsMultipleOfThreadExecutionWidth=0,
                  maxTotalThreadsPerThreadgroup=0,supportIndirectCommandBuffers=0,
                  requiredThreadsPerThreadgroup=(0,0,0),stageInputDescriptor=0),
    VERTEX: {},
    PIPELINE: dict(vertexFunction=0, fragmentFunction=0, vertexDescriptor=0,
                   rasterSampleCount=1, alphaToCoverageEnabled=0, alphaToOneEnabled=0,
                   rasterizationEnabled=1, inputPrimitiveTopology=0, supportIndirectCommandBuffers=0,
                   # Tessellation options are inert for non-patch draws.
                   maxTessellationFactor=16, tessellationPartitionMode=0, tessellationFactorScaleEnabled=0,
                   tessellationFactorFormat=0, tessellationControlPointIndexType=0,
                   tessellationFactorStepFunction=0, tessellationOutputWindingOrder=0,
                   depthAttachmentPixelFormat=0, stencilAttachmentPixelFormat=0, label=0),
    DEPTH: dict(depthCompareFunction=7, depthWriteEnabled=0, frontFaceStencil=0, backFaceStencil=0, label=0),
    FACE: dict(stencilCompareFunction=7, stencilFailureOperation=0, depthFailureOperation=0,
               depthStencilPassOperation=0, readMask=0xffffffff, writeMask=0xffffffff),
    SAMPLER: dict(minFilter=0, magFilter=0, mipFilter=0, sAddressMode=0,
                  tAddressMode=0, rAddressMode=0, compareFunction=0, maxAnisotropy=1,
                  supportArgumentBuffers=0, normalizedCoordinates=1, lodMinClamp=0., lodMaxClamp=3.402823466e38, borderColor=0, label=0),
    ATTR: dict(format=0, offset=0, bufferIndex=0),
    LAYOUT: dict(stride=0, stepFunction=1, stepRate=1),
    COLOR: dict(pixelFormat=0, writeMask=15, blendingEnabled=0, sourceRGBBlendFactor=1,
                destinationRGBBlendFactor=0, rgbBlendOperation=0, sourceAlphaBlendFactor=1,
                destinationAlphaBlendFactor=0, alphaBlendOperation=0),
}
ARRAYS = {
    (COMPUTE, 'buffers'): (BUFFER_SLOT, 31),
    (PIPELINE, 'vertexBuffers'): (BUFFER_SLOT, 31),
    (PIPELINE, 'fragmentBuffers'): (BUFFER_SLOT, 31),
    ('MTLStageInputOutputDescriptor', 'attributes'): (ATTR, 31),
    ('MTLStageInputOutputDescriptor', 'layouts'): (LAYOUT, 31),
    (VERTEX, 'attributes'): (ATTR, 31),
    (VERTEX, 'layouts'): (LAYOUT, 31),
    (PIPELINE, 'colorAttachments'): (COLOR, 8),
}
REFERENCES = {'stageInputDescriptor':'MTLStageInputOutputDescriptor',
              'name':'NSString', 'specializedName':'NSString', 'constantValues':'MTLFunctionConstantValues',
              'computeFunction':'MTLFunction','vertexFunction': 'MTLFunction', 'fragmentFunction': 'MTLFunction',
              'vertexDescriptor': VERTEX, 'label': 'NSString'}
BOOL_FIELDS = {'threadGroupSizeIsMultipleOfThreadExecutionWidth', 'supportArgumentBuffers',
               'blendingEnabled', 'depthWriteEnabled', 'rasterizationEnabled',
               'alphaToCoverageEnabled', 'alphaToOneEnabled', 'supportIndirectCommandBuffers',
               'inheritPipelineState', 'inheritBuffers', 'retainedReferences'}


def launch_key(vm, fn, constant, limits):
    """Compare requested MSL inputs without retaining source, function names or pointers."""
    record = vm.function_records.get(fn)
    function = source_input = None
    if record:
        if record.get('binary'):
            request = ['metallib', record['sha256'], vm.metal_functions[fn]]
        else:
            request = [record['sha256'], record['version'], record['fastMath'],
                       record.get('optimization'), vm.metal_functions[fn]]
            if 'macroSha256' in record:
                request.append(record['macroSha256'])
            # The normal identity includes language version and remains
            # authoritative for replay. Also compare the same source,
            # macros, math mode, optimization and function across dialects.
            common = [request[0], *request[2:]]
            source_input = hashlib.sha256(json.dumps(common, separators=(',', ':')).encode()).digest()
        function = hashlib.sha256(json.dumps(request, separators=(',', ':')).encode()).digest()
    return (function, constant or hashlib.sha256(b'').digest(),
            struct.pack('<II', limits['threadExecutionWidth'], limits['maxTotalThreadsPerThreadgroup']),
            source_input)


class PipelineABI:
    def __init__(self, vm):
        self.vm = vm
        self.lib = None
        self.pipelines = {}
        self.compute = {}
        self.constant_keys = {}
        self.specialized_names = {}
        self.launch_keys = {}
        self.compute_count = 0
        self.cache_capacity = 0
        self.cache_hits = self.cache_evictions = 0
        self.library_keys = {}
        self.function_keys = {}
        self.compute_keys = {}
        self.idle_compute = OrderedDict()
        self.samplers = {}
        self.unused_layouts = self.deferred_vertex_defaults = 0
        self._owned = {}
        self._arrays = {}
        self.render_creates = 0

    def _bind(self):
        if self.lib is not None:
            return self.lib
        require(ct.sizeof(Graphics) == 776, 'RMGraphics ABI mismatch')
        require(ct.sizeof(ColorAttachment) == 36, 'RMColorAttachment ABI mismatch')
        lib = self.vm.metal.lib
        lib.rm_pipeline_attachments.argtypes = [P,P,P,ct.POINTER(Graphics),U,U]
        lib.rm_pipeline_attachments.restype = P
        if hasattr(lib, 'rm_pipeline_raster'):
            lib.rm_pipeline_raster.argtypes = [P,P,P,ct.POINTER(Graphics),U,U,U,U]
            lib.rm_pipeline_raster.restype = P
        if hasattr(lib, 'rm_pipeline_color_mask'):
            lib.rm_pipeline_color_mask.argtypes = [P,P,P,ct.POINTER(Graphics),U,U,U,U,U]
            lib.rm_pipeline_color_mask.restype = P
        if hasattr(lib, 'rm_pipeline_mrt'):
            lib.rm_pipeline_mrt.argtypes = [P,P,P,ct.POINTER(Graphics),U,U,U,U,ct.POINTER(ColorAttachment)]
            lib.rm_pipeline_mrt.restype = P
        lib.rm_compute_limit.argtypes = [P,U]
        lib.rm_compute_limit.restype = U
        if hasattr(lib, 'rm_pipeline_compute'):
            lib.rm_pipeline_compute.argtypes = [P,P,U,ct.c_bool,U,U,U]
            lib.rm_pipeline_compute.restype = P
        lib.rm_sampler_ex.argtypes = [P]+[U]*9+[ct.c_float,ct.c_float,U]
        lib.rm_sampler_ex.restype = P
        self.lib = lib
        return lib

    def _retain(self, owner, key, ptr):
        slots = self._owned.setdefault(owner, {})
        old = slots.pop(key, 0)
        if ptr:
            slots[key] = self.vm.ref(ptr, 1)
        elif not slots:
            self._owned.pop(owner)
        if old:
            self.vm.ref(old, -1)

    def remember_library(self, ptr, data):
        if self.cache_capacity:
            self.library_keys[ptr] = hashlib.sha256(data).digest()

    def remember_function(self, ptr, library, name, specialization=None):
        binary = self.library_keys.get(library)
        if binary is not None:
            # Distinguish an ordinary function from an explicitly specialized
            # one with an empty constants table. Preserve the native call order.
            from reflection import constant_key
            values = None if specialization is None else constant_key(specialization, ordered=True)
            self.function_keys[ptr] = (binary, name, values)

    def _idle(self, key, handle):
        if key is None or not self.cache_capacity or getattr(self.vm, 'closing', False):
            self.vm.metal.destroy(handle)
            return
        old = self.idle_compute.pop(key, None)
        if old is None and len(self.idle_compute) >= self.cache_capacity:
            _, old = self.idle_compute.popitem(last=False)
        if old is not None:
            self.vm.metal.destroy(old)
            self.cache_evictions += 1
        self.idle_compute[key] = handle

    def _purge_idle(self):
        for handle in self.idle_compute.values():
            self.vm.metal.destroy(handle)
        self.idle_compute.clear()

    def release(self, ptr):
        self.constant_keys.pop(ptr, None)
        self.specialized_names.pop(ptr, None)
        self.library_keys.pop(ptr, None)
        self.function_keys.pop(ptr, None)
        handle = self.compute.pop(ptr, None)
        if handle:
            self.launch_keys.pop(handle, None)
            self._idle(self.compute_keys.pop(ptr, None), handle)
        for states in (self.pipelines, self.samplers):
            handle = states.pop(ptr, None)
            if handle:
                self.vm.metal.destroy(handle)
        for child in self._arrays.pop(ptr, ()):
            self.vm.ref(child, -1)
        for child in self._owned.pop(ptr, {}).values():
            self.vm.ref(child, -1)

    def close(self):
        self.constant_keys.clear()
        self.specialized_names.clear()
        self.launch_keys.clear()
        self.library_keys.clear()
        self.function_keys.clear()
        self.compute_keys.clear()
        self._purge_idle()
        for states in (self.pipelines, self.samplers, self.compute):
            for handle in states.values():
                self.vm.metal.destroy(handle)
            states.clear()
        owned, self._owned = self._owned, {}
        arrays, self._arrays = self._arrays, {}
        if getattr(self.vm, 'closing', False):
            # The final object sweep owns all remaining functions, libraries
            # and devices. Never walk back into a terminated guest's graph.
            return
        for children in arrays.values():
            for child in children:
                self.vm.ref(child, -1)
        for slots in owned.values():
            for ptr in slots.values():
                self.vm.ref(ptr, -1)

    def _array(self, owner, descriptor, kind, name):
        if name not in descriptor:
            element, count = ARRAYS[kind, name]
            descriptor[name] = self.vm.obj(element + 'Array',
                                           dict(element=element, count=count, entries={}))
            self._arrays.setdefault(owner, []).append(descriptor[name])
        return descriptor[name]

    def _entry(self, owner, array, index):
        require(index < array['count'], 'Metal descriptor index out of bounds')
        entries = array['entries']
        if index not in entries:
            kind = array['element']
            entries[index] = self.vm.obj(kind, DEFAULTS[kind].copy())
            self._arrays.setdefault(owner, []).append(entries[index])
        return entries[index]

    def reset_vertex_slot(self, array, index):
        # No backing object is needed for an unobserved default. An
        # existing slot may have escaped, so reset it in place by token.
        require(0 <= index < array['count'], 'Metal descriptor index out of bounds')
        entry = array['entries'].get(index)
        if entry is None:
            self.deferred_vertex_defaults += 1
        else:
            self.vm.objects[entry][1] = DEFAULTS[array['element']].copy()

    def _entries(self, desc, name, element):
        if name not in desc:
            return {}
        slots = self.vm.handle(desc[name], element + 'Array')['entries']
        return {i: self.vm.handle(p, element) for i, p in slots.items()}

    def _graphics(self, desc):
        colors = self._entries(desc, 'colorAttachments', COLOR)

        def snapshot(index):
            c = colors.get(index, DEFAULTS[COLOR])
            mask = c.get('writeMask', 15)
            require(0 <= mask <= 15, 'invalid color write mask')
            return (c['pixelFormat'], c['blendingEnabled'], c['sourceRGBBlendFactor'],
                    c['destinationRGBBlendFactor'], c['rgbBlendOperation'],
                    c['sourceAlphaBlendFactor'], c['destinationAlphaBlendFactor'],
                    c['alphaBlendOperation'], mask)

        first = snapshot(0)
        g = Graphics(*first[:-1])
        mrt = None
        if any(c['pixelFormat'] for i, c in colors.items() if i):
            # Keep the same slot numbers as the fragment function's [[color(n)]].
            # Do not retain references to live, mutable Metal descriptors.
            mrt = (ColorAttachment * 8)(*(snapshot(i) for i in range(8)))
        if desc['vertexDescriptor']:
            vertex = self.vm.handle(desc['vertexDescriptor'], VERTEX)
            attributes = self._entries(vertex, 'attributes', ATTR)
            for i, a in attributes.items():
                g.attributes[i][:] = a['format'], a['offset'], a['bufferIndex']
            for i, layout in self._entries(vertex, 'layouts', LAYOUT).items():
                # Some vertex-pulling pipelines configure shared buffer strides
                # without any fixed-function attributes. No VkVertexInputBinding
                # can be consumed in that case. Keep the guest descriptor intact.
                if (layout['stride'] and not any(a['format'] for a in attributes.values()) and
                        getattr(getattr(self.vm, 'extension', None), 'experimental_family', 0) == 2002):
                    self.unused_layouts += 1
                    continue
                # The 64-bit dynamic sentinel has a reserved word in RMGraphics.
                stride = layout['stride']
                g.layouts[i][:] = (0xffffffff if stride == (1 << 64)-1 else stride,
                                   layout['stepFunction'], layout['stepRate'])
        return g, first[-1], mrt

    def _render_request(self, state):
        vm = self.vm
        d = vm.handle(state['device'], 'MTLDevice')
        vs = vm.handle(state['vertexFunction'], 'MTLFunction')
        fs = vm.handle(state['fragmentFunction'], 'MTLFunction') if state['fragmentFunction'] else None
        lib = self._bind()
        args = (d, vs, fs, ct.byref(state['graphics']), state['depthAttachmentPixelFormat'],
                state['stencilAttachmentPixelFormat'])
        if state['mrtColors'] is not None:
            require(hasattr(lib, 'rm_pipeline_mrt'), 'rebuild reverse_molten.dll for multiple color attachments')
            return lib.rm_pipeline_mrt, (*args, state['rasterSampleCount'], state['rasterFlags'], state['mrtColors'])
        if state['writeMask'] != 15:
            require(hasattr(lib, 'rm_pipeline_color_mask'), 'rebuild reverse_molten.dll for color masks')
            return lib.rm_pipeline_color_mask, (*args, state['rasterSampleCount'], state['rasterFlags'], state['writeMask'])
        if state['rasterFlags'] or state['rasterSampleCount'] != 1:
            require(hasattr(lib, 'rm_pipeline_raster'), 'rebuild reverse_molten.dll for raster pipeline options')
            return lib.rm_pipeline_raster, (*args, state['rasterSampleCount'], state['rasterFlags'])
        return lib.rm_pipeline_attachments, args

    def _compile(self, state):
        fn, args = self._render_request(state)
        return fn(*args)

    def _error(self):
        raw = self.vm.metal.last_error()
        return raw.decode('utf-8', 'replace') if raw else 'unknown ReverseMolten error'

    def _pipeline(self, device, descriptor, error, *, suspend=False):
        vm = self.vm
        desc = vm.handle(descriptor, PIPELINE)
        samples = desc.get('rasterSampleCount', 1)
        require(samples in (1, 2, 4, 8, 16, 32, 64), 'invalid raster sample count')
        flags = (int(not desc.get('rasterizationEnabled', 1))
                 | (int(bool(desc.get('alphaToCoverageEnabled'))) << 1)
                 | (int(bool(desc.get('alphaToOneEnabled'))) << 2)
                 | (int(bool(desc.get('supportIndirectCommandBuffers'))) << 3))
        require(not desc.get('stencilAttachmentPixelFormat') or
                desc['stencilAttachmentPixelFormat']==desc['depthAttachmentPixelFormat']==260,
                'expected combined depth/stencil attachment')
        require(desc['vertexFunction'], 'missing vertex function')
        require(desc.get('inputPrimitiveTopology',0) in (0,1,2,3),'invalid primitive topology class')
        g, mask, mrt = self._graphics(desc)
        state = dict(device=device, vertexFunction=desc['vertexFunction'],
                     rasterFlags=flags, rasterSampleCount=samples, writeMask=mask, mrtColors=mrt,
                     topology=desc.get('inputPrimitiveTopology',0),
                     stencilAttachmentPixelFormat=desc.get('stencilAttachmentPixelFormat',0),
                     fragmentFunction=desc['fragmentFunction'], graphics=g, label=desc['label'],
                     depthAttachmentPixelFormat=desc['depthAttachmentPixelFormat'])
        require(g.pixel or mrt is not None or state['depthAttachmentPixelFormat'] or flags & 1
                or state['fragmentFunction'], 'pipeline has neither attachments nor a fragment function')
        if suspend and (jobs := getattr(getattr(getattr(vm, 'extension', None), 'threads', None), 'metal_jobs', None)):
            # _graphics made private copies of the mutable descriptor arrays.
            # The submitter retains the four objects referenced by the result.
            fn, args = self._render_request(state)
            refs = (device, state['vertexFunction'], state['fragmentFunction'], state['label'])
            selectors = ('newRenderPipelineStateWithDescriptor:error:',
                         'newRenderPipelineStateWithDescriptor:options:reflection:error:')
            if jobs.submit(device, selectors, fn, args, refs,
                           lambda h, reason: self._finish_render(state, error, h, reason)):
                return 0
            handle = fn(*args)
        else:
            handle = self._compile(state)
        return self._finish_render(state, error, handle, vm.metal.last_error() if not handle else None)

    def _finish_render(self, state, error, handle, message):
        vm = self.vm
        g, mrt = state['graphics'], state['mrtColors']
        flags, mask, samples = state['rasterFlags'], state['writeMask'], state['rasterSampleCount']
        if not handle:
            reason = message.decode('utf-8', 'replace') if message else 'unknown ReverseMolten error'
            if not g.pixel and mrt is None and not state['fragmentFunction'] and 'MTLPixelFormat' in reason:
                raise RuntimeError('reverse_molten.dll lacks depth-only render pipelines. '
                                   'Rebuild the backend with shadow-pass support. ' + reason)
            vm.trace.append('Metal render pipeline failed: ' + reason)
            failure = dict(stage='render', reason=reason, rasterFlags=flags, writeMask=mask,
                           samples=samples, color=g.pixel, depth=state['depthAttachmentPixelFormat'])
            if mrt is not None:
                failure['mrtColors'] = [
                    dict(slot=i, pixel=c.pixel, blend=c.blend, writeMask=c.writeMask)
                    for i, c in enumerate(mrt) if c.pixel
                ]
            vm.pipeline_failures.append(failure)
            if error:
                obj = vm.obj('NSError', dict(domain='ReverseMolten', code=1,
                                             localizedDescription=reason), True)
                vm.uc.mem_write(error, struct.pack('<Q', obj))
            return 0
        try:
            if getattr(vm, 'msl_capture', None) is not None:
                vm.msl_capture.link(vm, state)
            ptr = vm.obj('MTLRenderPipelineState', state)
        except BaseException:
            vm.metal.destroy(handle)
            raise
        self.pipelines[ptr] = handle
        try:
            for key in ('device', 'vertexFunction', 'fragmentFunction', 'label'):
                self._retain(ptr, key, state[key])
        except BaseException:
            vm.ref(ptr, -1)
            raise
        self.render_creates += 1
        vm.trace.append('Metal render pipeline ready color=%d depth=%d blend=%d' %
                        (g.pixel, state['depthAttachmentPixelFormat'], g.blend))
        if error:
            vm.uc.mem_write(error, bytes(8))
        return ptr

    def _with_options(self, device, op, args, *, suspend=False):
        from reflection import pipeline_info
        vm = self.vm
        desc, options, reflection, error = args[:4]
        if reflection:
            vm.abi.put(reflection, 'Q', 0)

        def fail(reason):
            vm.trace.append('Metal pipeline options failed: ' + reason)
            if error:
                info = dict(domain='ReverseMolten', code=1, reason=reason)
                vm.abi.put(error, 'Q', vm.obj('NSError', info, True))
            return 0

        render = op.startswith('newRenderPipelineState')
        if options & ~3:
            return fail('Unsupported pipeline options')
        if render:
            result = self._pipeline(device, desc, error, suspend=suspend and not (reflection and options))
            fn = None
        else:
            config = (vm.handle(desc, COMPUTE) if op.startswith('newComputePipelineStateWithDescriptor:')
                      else dict(computeFunction=desc))
            result = self._compute(device, config, error)
            fn = config['computeFunction']
        if result and reflection and options:
            try:
                info = pipeline_info(vm, result, fn)
            except NotImplementedError as exc:
                vm.ref(result, -1)
                return fail(str(exc))
            vm.abi.put(reflection, 'Q', info)
        return result

    def _compute(self,device,desc,error):
        vm=self.vm
        fn=desc['computeFunction']
        if desc.get('stageInputDescriptor'):
            stage=vm.handle(desc['stageInputDescriptor'],'MTLStageInputOutputDescriptor')
            require(not any(a['format'] for a in self._entries(stage,'attributes',ATTR).values()),
                    'nonempty compute stage inputs unsupported')
        lib=self._bind()
        native=vm.handle(device,'MTLDevice')
        maximum = desc.get('maxTotalThreadsPerThreadgroup', 0)
        multiple = bool(desc.get('threadGroupSizeIsMultipleOfThreadExecutionWidth', 0))
        required = desc.get('requiredThreadsPerThreadgroup', (0, 0, 0))
        extended = getattr(lib, 'rm_pipeline_compute', None)
        def build(shader):
            if extended is not None:
                return extended(native, shader, maximum, multiple, *required)
            if maximum or multiple or any(required):
                raise NotImplementedError('rebuild the Metal backend for compute pipeline options')
            return lib.rm_pipeline_attachments(native,shader,None,None,0,0)
        shader = vm.handle(fn, 'MTLFunction')
        identity = self.function_keys.get(fn)
        key = None
        if identity is not None and not desc.get('stageInputDescriptor'):
            key = (device, identity, maximum, multiple, tuple(required),
                   bool(desc.get('supportIndirectCommandBuffers')))
        h = self.idle_compute.pop(key, None)
        if h:
            self.cache_hits += 1
        else:
            h = build(shader)
            if not h and self.idle_compute:
                # Cached states can own native sampler indices. Release them
                # before treating a new allocation failure as a shader failure.
                self.cache_evictions += len(self.idle_compute)
                self._purge_idle()
                h = build(shader)
        if not h:
            key = None
            reason=self._error()
            from msl import retry_compute
            h=retry_compute(vm,native,fn,build,reason)
        if fn in vm.function_records:
            record=vm.function_records[fn]
            record.setdefault('compute',[]).append(dict(function=vm.metal_functions[fn],ready=bool(h)))
        if not h:
            vm.trace.append('Metal compute pipeline failed: '+reason)
            if error:vm.abi.put(error,'Q',vm.obj('NSError',dict(reason=reason),True))
            return 0
        ptr=vm.obj('MTLComputePipelineState',dict(device=device,label=desc.get('label',0),
                   supportIndirectCommandBuffers=desc.get('supportIndirectCommandBuffers', 0),
                   threadExecutionWidth=lib.rm_compute_limit(h,0),
                   maxTotalThreadsPerThreadgroup=lib.rm_compute_limit(h,1)))
        self._retain(ptr,'device',device)
        self._retain(ptr,'label',desc.get('label',0))
        self.compute[ptr]=h
        if key is not None:
            self.compute_keys[ptr] = key
        if extended is not None:
            state = vm.handle(ptr, 'MTLComputePipelineState')
            state.update(staticThreadgroupMemoryLength=lib.rm_compute_limit(h, 2),
                         requiredThreadsPerThreadgroup=tuple(lib.rm_compute_limit(h, i) for i in (3, 4, 5)))
        if getattr(vm, 'trace_launches', False):
            self.launch_keys[h] = launch_key(vm, fn, self.constant_keys.get(fn),
                                             vm.handle(ptr, 'MTLComputePipelineState'))
        self.compute_count += 1
        if error:vm.abi.put(error,'Q',0)
        vm.trace.append('Metal compute pipeline ready: '+vm.metal_functions[fn])
        return ptr

    def native(self, ptr):
        """Resolve a live native render pipeline or sampler handle."""
        if ptr in self.samplers:
            self.vm.handle(ptr, 'MTLSamplerState')
            return self.samplers[ptr]
        self.vm.handle(ptr, 'MTLRenderPipelineState')
        require(ptr in self.pipelines, 'unknown render pipeline')
        return self.pipelines[ptr]

    def _sampler(self, device, descriptor):
        vm = self.vm
        state = vm.handle(descriptor, SAMPLER).copy()
        state['device'] = device
        native = vm.handle(device, 'MTLDevice')
        values = [state[k] for k in ('minFilter', 'magFilter', 'mipFilter',
                                    'sAddressMode','tAddressMode','rAddressMode','compareFunction','maxAnisotropy')]
        handle = self._bind().rm_sampler_ex(native, *values, state['normalizedCoordinates']&1,
            state['lodMinClamp'],state['lodMaxClamp'],state['borderColor'])
        if not handle:
            vm.trace.append('Metal sampler failed: ' + self._error())
            return 0
        ptr = vm.obj('MTLSamplerState', state)
        self.samplers[ptr] = handle
        self._retain(ptr, 'device', device)
        self._retain(ptr, 'label', state['label'])
        vm.trace.append('Metal sampler ready min=%d mag=%d mip=%d s=%d t=%d r=%d compare=%d aniso=%d' % tuple(values))
        return ptr

    def _depth(self, device, descriptor):
        state = self.vm.handle(descriptor, DEPTH).copy()
        # A state is immutable even if its descriptor or a returned face changes.
        for key in FACE_KEYS:
            ptr = state[key]
            face = self.vm.handle(ptr, FACE) if ptr else DEFAULTS[FACE]
            ops = [face[field] for field in STENCIL_OPS]
            require(all(0 <= op < 8 for op in ops), 'invalid Metal stencil compare or operation')
            state[key] = (int.from_bytes(bytes(ops), 'little'), face['readMask'], face['writeMask'])
        require(state['depthCompareFunction'] < 8, 'invalid Metal depth compare function')
        state['device'] = device
        ptr = self.vm.obj('MTLDepthStencilState', state)
        self._retain(ptr, 'device', device)
        self._retain(ptr, 'label', state['label'])
        self.vm.trace.append('Metal depth state compare=%d write=%d' % self.depth_args(ptr))
        return ptr

    def depth_record(self, ptr):
        state = self.vm.handle(ptr, 'MTLDepthStencilState')
        front, back = (state[k] for k in FACE_KEYS)
        # Retain the original record for depth-only draws and default stencil.
        values = self.depth_args(ptr)
        return values if front == back == (7, 0xffffffff, 0xffffffff) else values + front + back

    def depth_args(self, ptr):
        """ReverseMolten RMRecord.args[5:7] for a render pass with depth."""
        state = self.vm.handle(ptr, 'MTLDepthStencilState')
        return state['depthCompareFunction'], state['depthWriteEnabled']

    def send(self, p, op, args, *, suspend=False):
        vm = self.vm
        obj = vm.objects.get(p)
        if not obj:
            return NotImplemented
        kind, value, _ = obj
        if kind == 'MTLDevice' and op == 'newArgumentEncoderWithArguments:':
            import argument_encoder
            return argument_encoder.descriptors(self, p, args[0])
        if kind == 'MTLBuffer' and op == 'gpuAddress':
            import argument_encoder
            return argument_encoder.gpu_word(vm, p, argument_encoder.POINTER)
        if kind == 'MTLTexture' and op == 'gpuResourceID':
            import argument_encoder
            return argument_encoder.gpu_word(vm, p, argument_encoder.TEXTURE)
        if kind == 'MTLFunction' and op == 'newArgumentEncoderWithBufferIndex:':
            import argument_encoder
            return argument_encoder.create(self, value, args[0])
        if kind == 'MTLArgumentEncoder':
            import argument_encoder
            return argument_encoder.send(self, p, value, op, args)
        if kind == 'MTLSamplerState' and op == 'gpuResourceID':
            import argument_encoder
            return argument_encoder.resource_id(self, p)
        if kind in ('MTLDevice', 'MTLLibrary') and op.endswith('completionHandler:'):
            queue = getattr(getattr(vm, 'extension', None), 'completions', None)
            if queue is not None:
                return queue.submit(p, kind, op, args)
        if kind in ('MTLFunction', 'MTLFunctionConstantValues', 'MTLFunctionConstant',
                    'MTLAttribute', 'MTLVertexAttribute',
                    'MTLBinding', 'MTLComputePipelineReflection', 'MTLRenderPipelineReflection', 'MTLLibrary') or (
                kind == 'Class' and value == 'MTLFunctionConstantValues'):
            import reflection
            reply = reflection.send(vm, p, kind, value, op, args)
            if reply is not NotImplemented:
                return reply
        if kind.startswith('MTL') and kind not in DEFAULTS and op in ('setLabel:', 'label'):
            if op == 'label':
                return vm.metal_labels.get(p, 0)
            if args[0]:
                vm.handle(args[0], 'NSString')
            old = vm.metal_labels.pop(p, 0)
            if args[0]:
                vm.metal_labels[p] = vm.ref(args[0], 1)
            vm.ref(old, -1)
            return 0
        if (kind == 'Class' and value in DEFAULTS and
                (op in ('new', 'alloc') or FACTORIES.get(op) == value or
                 (op == 'functionDescriptor' and value == 'MTLIntersectionFunctionDescriptor'))):
            ptr = vm.objc.alloc_instance(p)
            if op != 'alloc':
                vm.objects[ptr][1] = DEFAULTS[value].copy()
            elif (value == 'MTLCommandBufferDescriptor' and type(self) is PipelineABI
                  and (gate := getattr(vm, 'native_gate', None))):
                gate.capture_command_class(p, ptr)
            return vm.autorelease(ptr) if op in FACTORIES else ptr
        if kind == 'MTLDevice':
            if op in ('newComputePipelineStateWithDescriptor:options:reflection:error:',
                      'newComputePipelineStateWithFunction:options:reflection:error:',
                      'newRenderPipelineStateWithDescriptor:options:reflection:error:'):
                return self._with_options(p, op, args, suspend=suspend)
            if op=='newComputePipelineStateWithFunction:error:':
                return self._compute(p,dict(computeFunction=args[0]),args[1])
            if op == 'newRenderPipelineStateWithDescriptor:error:':
                return self._pipeline(p, *args[:2], suspend=suspend)
            if op == 'newSamplerStateWithDescriptor:':
                return self._sampler(p, args[0])
            if op == 'newDepthStencilStateWithDescriptor:':
                return self._depth(p, args[0])
        if kind in (COMPUTE, 'MTLComputePipelineState') and value and op == 'requiredThreadsPerThreadgroup':
            from unicorn.arm64_const import UC_ARM64_REG_X8
            require(op in value, 'rebuild the Metal backend for required threadgroup sizes')
            vm.abi.put(vm.uc.reg_read(UC_ARM64_REG_X8), '3Q', *value[op])
            return 0
        if kind == 'MTLComputePipelineState' and op in value:
            if op in ('maxTotalThreadsPerThreadgroup', 'threadExecutionWidth'):
                if gate := getattr(vm, 'native_gate', None):
                    gate.capture_host(p, op, kind, value)
            return value[op]
        if kind in ('MTLRenderPipelineState', 'MTLSamplerState', 'MTLDepthStencilState'):
            return value[op] if op in ('label', 'device') else NotImplemented
        if kind in (ATTR + 'Array', LAYOUT + 'Array', COLOR + 'Array', BUFFER_SLOT + 'Array'):
            if op in ('objectAtIndexedSubscript:', 'objectAtIndex:'):
                return self._entry(p, value, args[0])
            if op == 'setObject:atIndexedSubscript:':
                child, index = args[:2]
                element = value['element']
                if not child and element in (ATTR, LAYOUT):
                    self.reset_vertex_slot(value, index)
                    return 0
                source = vm.handle(child, element) if child else DEFAULTS[element]
                require(source is not None, 'uninitialized descriptor subscript')
                entry = self._entry(p, value, index)
                vm.objects[entry][1] = source.copy()
                return 0
            return NotImplemented
        if kind not in DEFAULTS:
            return NotImplemented
        if op == 'init':
            require(value is None, 'Metal descriptor initialized twice')
            vm.objects[p][1] = DEFAULTS[kind].copy()
            return p
        require(value is not None, 'uninitialized ' + kind)
        if kind in (ATTR, LAYOUT, COLOR, BUFFER_SLOT, 'MTLArgumentDescriptor') and op in ('copy', 'copyWithZone:'):
            return vm.obj(kind, value.copy())
        if kind in (VERTEX, 'MTLStageInputOutputDescriptor') and op in ('copy', 'copyWithZone:'):
            # Lazily populated descriptor arrays own their slots. Clone only
            # populated indices and keep the two descriptor graphs disjoint.
            data = {key: value[key] for key in DEFAULTS[kind]}
            result = vm.obj(kind, data)
            try:
                for name in ('layouts', 'attributes'):
                    if name not in value:
                        continue
                    element, _ = ARRAYS[kind, name]
                    array = self._array(result, data, kind, name)
                    target = vm.handle(array, element + 'Array')
                    for index, slot in self._entries(value, name, element).items():
                        entry = self._entry(array, target, index)
                        vm.objects[entry][1] = slot.copy()
                return result
            except BaseException:
                vm.ref(result, -1)
                raise
        if kind in (PIPELINE, VERTEX, COMPUTE) and op == 'reset':
            for child in self._owned.pop(p, {}).values():
                vm.ref(child, -1)
            # Preserve subscript object identity for any array the caller
            # obtained before resetting the descriptor.
            for (owner, key), (element, _) in ARRAYS.items():
                if kind == owner and key in value:
                    array = vm.handle(value[key], element+'Array')
                    for entry in array['entries'].values():
                        vm.objects[entry][1] = DEFAULTS[element].copy()
            value.update(DEFAULTS[kind])
            return 0
        if kind==PIPELINE:op={'sampleCount':'rasterSampleCount','setSampleCount:':'setRasterSampleCount:'}.get(op,op)
        if kind==SAMPLER and op in ('setLodMinClamp:','setLodMaxClamp:','lodMinClamp','lodMaxClamp'):
            from unicorn.arm64_const import UC_ARM64_REG_S0
            if op.startswith('set'):
                bits=vm.uc.reg_read(UC_ARM64_REG_S0)
                value['l'+op[4:-1]]=struct.unpack('<f',struct.pack('<I',bits))[0]
            else:
                vm.uc.reg_write(UC_ARM64_REG_S0,struct.unpack('<I',struct.pack('<f',value[op]))[0])
            return 0
        if kind == PIPELINE and op == 'vertexDescriptor' and not value[op]:
            ptr = vm.obj(VERTEX, DEFAULTS[VERTEX].copy())
            self._retain(p, op, ptr)
            vm.ref(ptr, -1)
            value[op] = ptr
        if (kind, op) in ARRAYS:
            array = self._array(p, value, kind, op)
            if kind == VERTEX and (gate := getattr(vm, 'native_gate', None)):
                gate.capture_vertex(p, op, value)
            return array
        if op.startswith('is') and op[2:3].isupper():
            key = op[2].lower() + op[3:]
            if key in BOOL_FIELDS and key in value:
                return value[key]
        if op in DEFAULTS[kind]:
            if kind == COLOR and getattr(vm, 'native_gate', None):
                vm.native_gate.capture_color(p, op, value)
            return value[op]
        if op.startswith('set') and op.endswith(':') and len(op) > 4:
            key = op[3].lower() + op[4:-1]
            if key == 'rGBBlendOperation':
                key = 'rgbBlendOperation'
            if key not in DEFAULTS[kind]:
                return NotImplemented
            new = args[0]
            if kind == BUFFER_SLOT and key == 'mutability':
                # Retain the hint but keep conservative Vulkan synchronization.
                require(new in (0, 1, 2), 'invalid pipeline buffer mutability')
            elif kind == COMPUTE and key == 'maxCallStackDepth':
                require(new == 1, 'nested linked calls unsupported')
            elif kind == LAYOUT and key == 'stride':
                require(0 <= new < 0xffffffff or new == (1 << 64)-1, 'invalid vertex stride')
            elif kind == 'MTLComputePassDescriptor' and key == 'dispatchType':
                require(new in (0, 1), 'invalid compute dispatch type')
            elif kind == COMPUTE and key == 'requiredThreadsPerThreadgroup':
                new = struct.unpack('<3Q', vm.uc.mem_read(new, 24))
                require(max(new) <= 0xffffffff, 'Metal threadgroup size overflow')
            elif kind == DEPTH and key in FACE_KEYS:
                # Both properties are @NSCopying, including when assigning one
                # descriptor to both faces. Adopt the copy's initial reference.
                if new:
                    new = vm.obj(FACE, vm.handle(new, FACE).copy())
                self._retain(p, key, new)
                vm.ref(new, -1)
            elif key in REFERENCES:
                if new:
                    vm.handle(new, REFERENCES[key])
                self._retain(p, key, new)
            elif key in BOOL_FIELDS:
                new &= 1
            else:
                require(0 <= new <= 0xffffffff, 'Metal descriptor integer overflow')
            value[key] = new
            return 0
        return NotImplemented
