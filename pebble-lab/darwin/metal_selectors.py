"""Side-effect-free Objective-C capability checks for bridged Metal objects.

Advertise implemented methods, independently of the supported argument ranges
and the values of hardware capability queries. Never try a send as a probe.
"""
from encoder_abi import (BINDINGS, BINDING_RANGES, BUFFERS, BYTES, CMD, COMMAND_TIMES,
                         COMPUTE, DEBUG_GROUPS, ENC, ENCODER_MARKERS, INDEXED, INDEXED_INDIRECT,
                         INDIRECT, OFFSETS, PASS_FENCES, RENDER_FENCES, PASS, COLOR, DEPTH, STENCIL, STRIDED)
from metal_abi import (BLIT, COPY_ALL, COPY_IMAGE, COPY_RANGE, DOWNLOAD, UPLOAD,
                       TEXTURE_DEFAULTS, TEXTURE_SETTERS)
from metal_device import ZERO_QUERIES
from pipeline_abi import ARRAYS, BOOL_FIELDS, DEFAULTS, PIPELINE
import shared_event


FILE_LOADERS = frozenset("""
    newDefaultLibrary newDefaultLibraryWithBundle:error: newLibraryWithFile:error:
    newLibraryWithURL:error:
""".split())

METHODS = {
    'MTLTextureDescriptor': {'init', 'resourceOptions', 'setResourceOptions:', 'copy', 'copyWithZone:',
                             'setSwizzle:', *TEXTURE_DEFAULTS, *TEXTURE_SETTERS},
    PASS: {'init', 'renderTargetArrayLength', 'setRenderTargetArrayLength:',
           'defaultRasterSampleCount', 'setDefaultRasterSampleCount:',
           'renderTargetWidth', 'renderTargetHeight', 'setRenderTargetWidth:', 'setRenderTargetHeight:'},
    COLOR + 'Array': {'objectAtIndexedSubscript:'},
    'MTLDevice': ZERO_QUERIES.union("""
        name registryID supportsTextureSampleCount: maxBufferLength recommendedMaxWorkingSetSize
        supportsBCTextureCompression isBCTextureCompressionSupported
        shouldMaximizeConcurrentCompilation setShouldMaximizeConcurrentCompilation: maximumConcurrentCompilationTaskCount
        currentAllocatedSize newCommandQueue newEvent newFence newHeapWithDescriptor:
        newCommandQueueWithMaxCommandBufferCount:
        newBufferWithLength:options: newBufferWithBytes:length:options:
        newBufferWithBytesNoCopy:length:options:deallocator: newTextureWithDescriptor:
        heapTextureSizeAndAlignWithDescriptor: heapBufferSizeAndAlignWithLength:options:
        minimumLinearTextureAlignmentForPixelFormat: minimumTextureBufferAlignmentForPixelFormat:
        newIndirectCommandBufferWithDescriptor:maxCommandCount:options:
        newComputePipelineStateWithFunction:error:
        newComputePipelineStateWithDescriptor:options:reflection:error:
        newRenderPipelineStateWithDescriptor:error:
        newSamplerStateWithDescriptor: newDepthStencilStateWithDescriptor:
    """.split()),
    'MTLLibrary': {'newFunctionWithName:'},
    'MTLFunction': {'name', 'patchType', 'patchControlPointCount'},
    'MTLFunctionConstant': {'name', 'type', 'index', 'required'},
    'MTLComputePipelineReflection': {'bindings', 'arguments'},
    'MTLRenderPipelineReflection': {'vertexBindings', 'fragmentBindings', 'vertexArguments', 'fragmentArguments'},
    'MTLFunctionConstantValues': {'init', 'reset', 'setConstantValue:type:atIndex:',
                                  'setConstantValue:type:withName:', 'setConstantValues:type:withRange:'},
    'MTLEvent': {'device'},
    'MTLFence': {'device'},
    'MTLCommandQueue': {'commandBuffer', 'device', 'commandBufferWithDescriptor:',
                        'commandBufferWithUnretainedReferences'},
    CMD: set(COMMAND_TIMES).union("""
        device commandQueue retainedReferences errorOptions
        encodeSignalEvent:value: encodeWaitForEvent:value: computeCommandEncoder
        computeCommandEncoderWithDispatchType: computeCommandEncoderWithDescriptor:
        blitCommandEncoder renderCommandEncoderWithDescriptor:
        addScheduledHandler: addCompletedHandler: presentDrawable: presentDrawable:afterMinimumDuration: enqueue commit
        waitUntilScheduled waitUntilCompleted status error
    """.split()),
    COMPUTE: set("""
        device dispatchType endEncoding setComputePipelineState: useResource:usage: useResources:count:usage:
        executeCommandsInBuffer:withRange: setBuffer:offset:atIndex: setBufferOffset:atIndex:
        setBytes:length:atIndex: setTexture:atIndex: setSamplerState:atIndex:
        setThreadgroupMemoryLength:atIndex: dispatchThreads:threadsPerThreadgroup:
        dispatchThreadgroups:threadsPerThreadgroup:
        dispatchThreadgroupsWithIndirectBuffer:indirectBufferOffset:threadsPerThreadgroup:
        memoryBarrierWithResources:count: memoryBarrierWithScope:
    """.split()),
    ENC: set("""
        device endEncoding setColorStoreAction:atIndex: setDepthStoreAction: setStencilStoreAction:
        setRenderPipelineState: setDepthStencilState: setDepthBias:slopeScale:clamp:
        setTriangleFillMode: setDepthClipMode: setStencilReferenceValue: setViewport:
        setStencilFrontReferenceValue:backReferenceValue: setBlendColorRed:green:blue:alpha:
        memoryBarrierWithScope:afterStages:beforeStages:
        memoryBarrierWithResources:count:afterStages:beforeStages:
        setViewports:count: setScissorRect: setScissorRects:count: setCullMode:
        setFrontFacingWinding: drawPrimitives:vertexStart:vertexCount:
        drawPrimitives:vertexStart:vertexCount:instanceCount:
        drawPrimitives:vertexStart:vertexCount:instanceCount:baseInstance:
    """.split()).union(BINDINGS, BUFFERS, BYTES, OFFSETS, STRIDED, {
        INDIRECT, INDEXED_INDIRECT, INDEXED, INDEXED + 'instanceCount:',
        INDEXED + 'instanceCount:baseVertex:baseInstance:'}),
    BLIT: {UPLOAD, COPY_IMAGE, DOWNLOAD, COPY_ALL, COPY_RANGE, UPLOAD+'options:', DOWNLOAD+'options:',
           'device', 'endEncoding', 'synchronizeResource:',
           'synchronizeTexture:slice:level:', 'optimizeContentsForGPUAccess:', 'optimizeContentsForCPUAccess:',
           'copyFromBuffer:sourceOffset:toBuffer:destinationOffset:size:',
           'fillBuffer:range:value:', 'generateMipmapsForTexture:'},
    'MTLBuffer': set("""
        allocatedSize heap heapOffset
        device length storageMode resourceOptions cpuCacheMode contents didModifyRange:
        newTextureWithDescriptor:offset:bytesPerRow:
    """.split()),
    'MTLTexture': set("""
        allocatedSize heap heapOffset
        resourceOptions cpuCacheMode storageMode hazardTrackingMode buffer bufferOffset
        bufferBytesPerRow parentTexture parentRelativeLevel parentRelativeSlice arrayLength
        swizzle newTextureViewWithPixelFormat:textureType:levels:slices:swizzle:
        textureType newTextureViewWithPixelFormat: newTextureViewWithPixelFormat:textureType:levels:slices:
        replaceRegion:mipmapLevel:slice:withBytes:bytesPerRow:bytesPerImage:
        getBytes:bytesPerRow:bytesPerImage:fromRegion:mipmapLevel:slice:
        replaceRegion:mipmapLevel:withBytes:bytesPerRow: getBytes:bytesPerRow:fromRegion:mipmapLevel:
    """.split()),
    'MTLHeapDescriptor': set("""
        init size setSize: storageMode setStorageMode: type setType: cpuCacheMode setCpuCacheMode:
        hazardTrackingMode setHazardTrackingMode:
    """.split()),
    'MTLHeap': set("""
        device size type cpuCacheMode storageMode hazardTrackingMode newTextureWithDescriptor:
        newTextureWithDescriptor:offset: newBufferWithLength:options: newBufferWithLength:options:offset:
    """.split()),
    'MTLRenderPipelineState': {'device'},
    'MTLDepthStencilState': {'device'},
    'MTLSamplerState': {'device'},
    'MTLArgumentEncoder': {'device', 'encodedLength', 'alignment', 'setArgumentBuffer:offset:',
                           'setArgumentBuffer:startOffset:arrayElement:', 'setSamplerState:atIndex:',
                           'setSamplerStates:withRange:'},
}
for kind, clear in ((COLOR, 'Color'), (DEPTH, 'Depth'), (STENCIL, 'Stencil')):
    METHODS[kind] = set("""
        level setLevel: slice setSlice: depthPlane setDepthPlane: texture setTexture:
        loadAction setLoadAction: storeAction setStoreAction:
        resolveTexture setResolveTexture: resolveLevel setResolveLevel:
        resolveSlice setResolveSlice: resolveDepthPlane setResolveDepthPlane:
    """.split()) | {'clear' + clear, 'setClear' + clear + ':'}
METHODS[DEPTH].update(('depthResolveFilter', 'setDepthResolveFilter:'))
METHODS[STENCIL].update(('stencilResolveFilter', 'setStencilResolveFilter:'))
for selector, (_, _, _, compute) in BINDING_RANGES.items():
    METHODS[COMPUTE if compute else ENC].add(selector)
METHODS[CMD].update(DEBUG_GROUPS)
for encoder in (BLIT, COMPUTE, ENC):
    METHODS[encoder].update(ENCODER_MARKERS)
    METHODS[encoder].update(RENDER_FENCES if encoder == ENC else PASS_FENCES)

for descriptor, fields in DEFAULTS.items():
    properties = METHODS.setdefault(descriptor, {'init'})
    for field in fields:
        suffix = field[0].upper() + field[1:]
        properties.update((field, 'set' + suffix + ':'))
        if field in BOOL_FIELDS:
            properties.add('is' + suffix)
    if 'rgbBlendOperation' in fields:
        properties.add('setRGBBlendOperation:')
for descriptor, field in ARRAYS:
    METHODS[descriptor].add(field)
    METHODS.setdefault(ARRAYS[descriptor, field][0] + 'Array', set()).add('objectAtIndexedSubscript:')
METHODS[PIPELINE].update(('sampleCount', 'setSampleCount:'))
for descriptor in ('MTLVertexDescriptor', 'MTLStageInputOutputDescriptor'):
    METHODS[descriptor].update(('copy', 'copyWithZone:'))


def supports(vm, kind, value, name):
    if kind in ('MTLVertexAttribute', 'MTLAttribute'):
        return name in ('name', 'attributeIndex', 'attributeType', 'isActive', 'isPatchData', 'isPatchControlPointData')
    if kind == 'MTLBinding':
        return isinstance(value, dict) and name in value and name != 'flags'
    if kind == PASS and name in ('colorAttachments', 'depthAttachment', 'stencilAttachment'):
        return bool(value and name in value)
    if kind == 'MTLDevice' and name == 'newArgumentEncoderWithArguments:':
        return all(hasattr(vm.metal.lib, f) for f in ('rm_buffer_gpu_address', 'rm_texture_gpu_id'))
    if kind == 'MTLArgumentEncoder' and name in (
            'setBuffer:offset:atIndex:', 'setTexture:atIndex:', 'setBuffers:offsets:withRange:',
            'setTextures:withRange:'):
        return bool(value and 'types' in value)
    if kind == 'MTLBuffer' and name == 'gpuAddress':
        return hasattr(vm.metal.lib, 'rm_buffer_gpu_address')
    if kind == 'MTLTexture' and name == 'gpuResourceID':
        return hasattr(vm.metal.lib, 'rm_texture_gpu_id')
    if kind == 'MTLDevice' and name == 'newSharedEvent':
        return shared_event.available(vm)
    if kind == shared_event.SHARED:
        if name in ('device', 'signaledValue', 'setSignaledValue:'):
            return True
        if name in (shared_event.CPU_WAIT, shared_event.NOTIFY):
            return bool(getattr(vm.extension, 'queues', None))
    if kind == shared_event.LISTENER:
        return name in ('init', 'initWithDispatchQueue:', 'dispatchQueue')
    if kind in ('MTLDevice', 'MTLLibrary') and name.endswith('completionHandler:'):
        from metal_completion import METHODS as ASYNC_METHODS
        sync = ASYNC_METHODS.get((kind, name))
        return bool(sync and getattr(vm.extension, 'completions', None)
                    and supports(vm, kind, value, sync))
    if name in ('label', 'setLabel:') and kind not in DEFAULTS:
        return True
    if name in METHODS.get(kind, ()):
        return True
    if kind == 'MTLDevice':
        if name == 'newRenderPipelineStateWithDescriptor:options:reflection:error:':
            return hasattr(vm.metal.lib, 'rm_reflect_render')
        if name in FILE_LOADERS:
            return bool(getattr(vm.extension, 'process_files', False) or getattr(vm.extension, 'readonly', None))
        if name == 'newLibraryWithData:error:':
            return getattr(vm.extension, 'dispatch_data', None) is not None
        if name == 'newLibraryWithSource:options:error:':
            return vm.runtime_compilation
        if name in ('maxThreadsPerThreadgroup', 'maxThreadgroupMemoryLength'):
            return hasattr(vm.metal.lib, 'rm_device_compute_limit')
    if kind == 'MTLFunction' and name == 'newArgumentEncoderWithBufferIndex:':
        return all(hasattr(vm.metal.lib, f) for f in ('rm_sampler_layout', 'rm_sampler_gpu_id'))
    if kind == 'MTLSamplerState' and name == 'gpuResourceID':
        return hasattr(vm.metal.lib, 'rm_sampler_gpu_id')
    if kind in ('MTLLibrary', 'MTLFunction') and name == 'device':
        return bool(vm.extension)
    if kind == 'MTLLibrary' and name == 'functionNames':
        return hasattr(vm.metal.lib, 'rm_library_names')
    if ((kind == 'MTLFunction' and name in ('functionType', 'functionConstantsDictionary',
                                               'vertexAttributes', 'stageInputAttributes'))
            or (kind == 'MTLLibrary' and name in ('newFunctionWithName:constantValues:error:',
                                                   'newFunctionWithDescriptor:error:'))
            or (kind == 'MTLDevice' and name == 'newComputePipelineStateWithFunction:options:reflection:error:')):
        return all(hasattr(vm.metal.lib, fn) for fn in ('rm_reflect_function', 'rm_specialize_function'))
    if kind == 'MTLComputePipelineState':
        return name in value
    if kind == 'MTLTexture':
        return (name in TEXTURE_DEFAULTS or name in ('isFramebufferOnly', 'framebufferOnly')
                or (name == 'device' and bool(value and name in value)))
    return False
