"""Bounded execution of trusted ARM64 macOS CLI and single-view Metal applications."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import posixpath
import re
import sys
import time

from bundle import Program, guest_fonts, guest_inputs
from image import require, reserved_name
from guest_errors import EventLoopReady, PreviewClosed, PresentLimit
from metal_device import Metal
from readback import GRID_RUN_LIMIT
from memory_file import guest_writer_open

BASE = Path(__file__).resolve().parents[1]
ROOT = BASE.parent
CXX = BASE / 'build/libc++.1.dylib'
BACKEND = ROOT / 'target/release/reverse_molten.dll'


def engine_digest(loaded, directory):
    """Unicorn otherwise falls back silently when an explicitly selected DLL fails."""
    loaded = Path(loaded)
    if directory:
        try:
            expected = Path(directory) / 'unicorn.dll'
            matches = expected.is_file() and expected.samefile(loaded)
        except (ValueError, OSError):
            matches = False
        require(matches, 'requested LIBUNICORN_PATH engine was not loaded')
    with loaded.open('rb') as dll:
        return hashlib.file_digest(dll, 'sha256').hexdigest()


def load_engine(directory=None):
    """Select a trusted CPU engine before importing the bindings, then verify it."""
    previous = os.getenv('LIBUNICORN_PATH')
    selected = previous
    if directory is not None:
        require((directory / 'unicorn.dll').is_file(), 'expected an engine directory containing unicorn.dll')
        selected = str(directory.resolve(strict=True))
        os.environ['LIBUNICORN_PATH'] = selected
    try:
        from runtime import u
        from unicorn.unicorn_py3.unicorn import uclib
        return u, engine_digest(uclib._name, selected)
    finally:
        if directory is not None:
            if previous is None:
                os.environ.pop('LIBUNICORN_PATH', None)
            else:
                os.environ['LIBUNICORN_PATH'] = previous


def open_guest(path, system, *, libraries=(), image=None, gpu=None, timeout=300, deadline=None,
               backend=None, msl_ceiling=None, retry=False, frameworks=None):
    """Create a process, shared with the version-checked benchmark harness."""
    from runtime import Darwin
    vm = Darwin(path, image=image, frameworks=frameworks, diagnostic=True, libraries=libraries,
                extension=system, runtime_compilation=True, heap_limit=3 << 30,
                allocation_limit=512 << 20, msl_ceiling=msl_ceiling, gpu=gpu,
                deadline=deadline, backend=backend)
    vm.event_timeout = int(timeout * 1e6)
    vm.msl_retry = retry
    return vm


def describe(image, libraries):
    return dict(architecture='arm64', container='universal' if image.fat else 'thin',
                arm64Sha256=hashlib.sha256(image.raw).hexdigest(), fixups=image.style,
                linkedLibraries=len(libraries), dylibDependencies=len(image.libs),
                transitiveLibraries=sum(item.image.install_name not in image.libs for item in libraries),
                libraryInitializers=sum(len(item.image.initializers) for item in libraries),
                imports=len(set(image.binds.values())), initializers=len(image.initializers),
                metalImports=sorted({n[1:] for obj in [image, *(lib.image for lib in libraries)]
                                    for n in obj.binds.values()
                                    if n in ('_MTLCreateSystemDefaultDevice', '_MTLCopyAllDevices')}))


def dependencies(image, libraries):
    """Describe static dependencies without printing arbitrary install paths."""
    refs = {name for obj in [image, *(lib.image for lib in libraries)] for name in obj.libs}
    linked = {lib.image.install_name for lib in libraries}
    cxx = '/usr/lib/libc++.1.dylib'
    frameworks = set()
    for name in refs:
        if name.startswith('/System/Library/Frameworks/'):
            frameworks.update(re.findall(r'/([A-Za-z][A-Za-z0-9_]{0,63})\.framework/', name))
    return dict(frameworks=sorted(frameworks),
                libcxx='linked' if cxx in linked else 'unlinked' if cxx in refs else 'unused',
                swiftLibraries=sum(name.startswith('/usr/lib/swift/') for name in refs),
                unresolvedRelativeLibraries=sum(name.startswith('@') for name in refs - linked))


def host_counters(vm):
    system, gate = vm.extension, vm.native_gate
    math, allocations, swift, nil_arc = gate.pending_calls() if gate else (0, 0, 0, 0)
    extra = sum(gate.all_arc_counts())-sum(gate.collected_arc) if gate else 0
    if gate:
        extra += gate.state.nil_messages - gate.nil_messages
    return dict(hostThreadNanoseconds=time.thread_time_ns()-system.thread_start_ns,
                allocatorImports=sum(vm.events[name] for name in system.unary_imports)+allocations,
                reusedAllocationBytes=system.reused_bytes,
                nativeMathCalls=gate.math_calls+math if gate else 0,
                inlineThreadLocalCalls=gate.state.inline_tlv if gate else 0,
                inlineVectorCalls=gate.state.vector_calls if gate else 0,
                inlineReallocCalls=gate.state.inline_realloc if gate else 0,
                inlineCallocCalls=gate.state.inline_calloc if gate else 0,
                nativeAllocatorCalls=gate.unary_calls+allocations if gate else 0,
                nativeSwiftCalls=gate.swift_calls+swift if gate else 0,
                nativeNilArcCalls=gate.nil_arc_calls+nil_arc if gate else 0,
                nativeObjCCalls=gate.objc_calls+nil_arc+extra if gate else 0)


def submission_times(enc):
    """Synchronous wall times, separate from CPU thread and device timestamps."""
    return dict(drawableReadbackNanoseconds=enc.readback_ns,
                multiDrawIndirectDraws=enc.multi_draws, multiDrawIndirectCalls=enc.multi_calls,
                compactIndirectRecordsSaved=enc.packed_draw_savings,
                packNanoseconds=enc.pack_ns, recordNanoseconds=enc.record_ns,
                commitNanoseconds=enc.commit_ns, waitNanoseconds=enc.wait_ns)


def presentation_stats(enc):
    """Elapsed time between completed drawable presentations, across views."""
    first = getattr(enc, 'first_present_time', None)
    last = getattr(enc, 'latest_present_time', None)
    if enc.presented < 2 or first is None or last is None or last <= first:
        return {}
    return dict(presentationSeconds=round(last-first, 9))


def counters(vm):
    enc, metal, system = vm.encoder, vm.metal_abi, vm.extension
    versions = {}
    for item in vm.compilations:
        version = item['version']
        versions[version] = versions.get(version, 0) + 1
    return dict(
        enteredMain=vm.entered_main, initialized=vm.initialized,
        **(dict(registeredTextRegions=vm.text_regions) if getattr(vm, 'text_regions', 0) else {}),
        unboundImports=len(vm.missing), device=vm.adapter_name,
        deviceEnumerations=vm.events['MTLCopyAllDevices'],
        deviceRequests=vm.events['MTLCreateSystemDefaultDevice'],
        **(dict(simd32Queries=getattr(metal, 'simd32_queries', 0),
                simd32Accepted=getattr(metal, 'simd32_accepted', 0))
           if getattr(system, 'experimental_family', 0) == 5001 else {}),
        **(dict(peakMetalHeapBytes=metal.heap_peak, metalHeapCreates=metal.heap_creates,
                sharedMetalHeapCreates=metal.shared_heap_creates) if getattr(metal, 'heap_creates', 0) else {}),
        mslRequests=len(vm.compilations), mslVersions=versions, fileLibraries=metal.file_libraries,
        dataLibraries=metal.data_libraries, renderPipelines=getattr(vm.pipeline, 'render_creates', 0),
        dispatchDataBytes=system.dispatch_data.live, peakDispatchDataBytes=system.dispatch_data.peak,
        macroRequests=sum(bool(r.get('macroCount')) for r in vm.compilations),
        acceptedLibraries=sum(r['accepted'] for r in vm.compilations),
        manifestHits=sum(bool(r.get('manifestHit')) for r in vm.compilations),
        manifestMisses=sum(bool(r.get('manifestMiss')) for r in vm.compilations),
        distinctSources=len({r['sha256'] for r in vm.compilations}),
        implicitStdlib=sum(bool(r.get('implicitStdlib')) for r in vm.compilations),
        versionFallbacks=sum(bool(r.get('compatibilityMode')) for r in vm.compilations),
        computePipelines=vm.pipeline.compute_count, pipelineFailures=len(vm.pipeline_failures),
        unusedVertexLayouts=getattr(vm.pipeline, 'unused_layouts', 0),
        computeCacheSize=vm.pipeline.cache_capacity, computeCacheHits=vm.pipeline.cache_hits,
        computeCacheEvictions=vm.pipeline.cache_evictions, idleComputePipelines=len(vm.pipeline.idle_compute),
        submissions=enc.submissions, backendBatches=enc.vulkan_submissions,
        **(dict(depthAttachmentCopies=enc.depth_snapshots) if getattr(enc, 'depth_snapshots', 0) else {}),
        **(dict(parallelRenderPasses=enc.parallel_passes, parallelRenderChildren=enc.parallel_children,
                maxOpenRenderChildren=enc.max_parallel_children) if getattr(enc, 'parallel_passes', 0) else {}),
        activeCommandBuffers=len(enc.active), liveBlockCopies=len(vm.callbacks.copies),
        liveBlockByrefs=len(vm.callbacks.byrefs),
        compilationCallbacks=system.completions.completed,
        pendingCompilationCallbacks=system.completions.pending,
        dispatchQueueJobs=system.queues.completed, pendingDispatchJobs=system.queues.pending,
        dispatchApplyIterations=system.queues.iterations,
        debugGroups=enc.debug_groups, debugSignposts=enc.debug_signposts, peakDebugDepth=enc.debug_peak,
        **(dict(unmatchedDebugPops=enc.unmatched_debug_pops, unclosedDebugGroups=enc.unclosed_debug_groups)
           if enc.relaxed_debug_groups else {}),
        gpuNanoseconds=enc.gpu_nanoseconds, gpuTimedBatches=enc.gpu_timed_batches,
        backendSeconds=round(enc.backend_seconds, 6), longestBatchSeconds=round(enc.longest_batch_seconds, 6),
        **(dict(submissionWorkers=enc.worker_waits.report()) if getattr(enc, 'worker_waits', None)
           and enc.worker_waits.attempts else {}),
        deferredColorDefaults=getattr(enc, 'lazy_color_slots', 0),
        materializedColorDefaults=getattr(enc, 'color_materializations', 0),
        unchangedAttachmentTextures=getattr(enc, 'unchanged_textures', 0),
        sleepSeconds=round(system.threads.sleep_seconds, 6),
        guestThreads=len(system.threads.threads), contextSwitches=system.threads.switches,
        **(dict(metalBuilds=system.threads.metal_jobs.report()) if getattr(system.threads, 'metal_jobs', None) else {}),
        createdThreads=system.threads.created, recycledStacks=system.threads.recycled,
        scheduledYields=system.threads.hint_yields,
        guestBlockVisits=system.threads.block_visits,
        **(dict(parallel=system.threads.parallel.report()) if getattr(system.threads, 'parallel', None) else {}),
        **(dict(mainThreadScheduling=dict(shortSlices=system.threads.short_slices,
                                          handoffs=system.threads.handoffs))
           if getattr(system.threads, 'prefer_main', False) else {}),
        inlineSliceClock=bool(system.threads.clock and system.threads.clock.inline),
        parallelCaller=bool(getattr(vm, 'parallel_caller', False)),
        **(dict(blockProfile=system.threads.block_profile.snapshot(final=True))
           if system.threads.block_profile else {}),
        clockCalls=sum(vm.events[n] for n in ('clock', 'clock_gettime', 'clock_gettime_nsec_np', 'mach_absolute_time', 'mach_continuous_time',
                                              'gettimeofday', 'CACurrentMediaTime', 'GetCurrentEventTime')),
        nativeImports=bool(vm.native_gate),
        nativeNilMessages=vm.native_gate.state.nil_messages if vm.native_gate else 0,
        inlineImportCalls=vm.native_gate.state.inline_calls if vm.native_gate else 0,
        inlineMathCalls=vm.native_gate.state.inline_math if vm.native_gate else 0,
        inlineClockCalls=vm.native_gate.clock_calls if vm.native_gate else 0,
        inlineUnsafeClaims=vm.native_gate.unsafe_claims if vm.native_gate else 0,
        inlinePatternCalls=vm.native_gate.pattern_calls if vm.native_gate else 0,
        inlineFormatCalls=vm.native_gate.format_calls if vm.native_gate else 0,
        inlinePthreadSpecificCalls=vm.native_gate.state.tsd_calls if vm.native_gate else 0,
        inlineFreadCalls=vm.native_gate.state.file_calls if vm.native_gate else 0,
        inlineFreadBytes=vm.native_gate.state.file_bytes if vm.native_gate else 0,
        inlineLockCalls=vm.native_gate.state.lock_calls if vm.native_gate else 0,
        inlineFoundationLockCalls=vm.native_gate.host.locks if vm.native_gate else 0,
        inlineHeapQueries=vm.native_gate.heap_hits if vm.native_gate else 0,
        inlineResourceSends=vm.native_gate.resource_calls if vm.native_gate else 0,
        inlineTextureLinks=vm.native_gate.texture_links if vm.native_gate else 0,
        inlineStorageQueries=vm.native_gate.storage_queries if vm.native_gate else 0,
        interleavedResourceQueries=vm.native_gate.interleaved_queries if vm.native_gate else 0,
        inlineBulkCalls=vm.native_gate.bulk_calls if vm.native_gate else 0,
        inlinePoolMessages=vm.native_gate.pools.messages if vm.native_gate else 0,
        inlinePoolFunctions=vm.native_gate.pools.functions if vm.native_gate else 0,
        inlineComputeLimitQueries=vm.native_gate.host.queries if vm.native_gate else 0,
        inlineRWLockCalls=vm.native_gate.state.rw_calls if vm.native_gate else 0,
        inlineThreadIdentityCalls=vm.native_gate.state.identity_calls if vm.native_gate else 0,
        inlineUnfairLockCalls=vm.native_gate.state.unfair_calls if vm.native_gate else 0,
        directAllocatorCalls=system.arena.state.direct if system.arena else 0,
        inlineAllocatorCalls=system.arena.state.inlined if system.arena else 0,
        nativeResourceCalls=sum(vm.native_gate.all_arc_counts()) if vm.native_gate else 0,
        nativeStrongStores=vm.native_gate.ownership_counts()[2] if vm.native_gate else 0,
        inlineStrongStores=vm.native_gate.state.inline_stores if vm.native_gate else 0,
        inlineComputeDispatches=vm.native_gate.state.inline_dispatches if vm.native_gate else 0,
        inlineComputeBarriers=vm.native_gate.state.inline_barriers if vm.native_gate else 0,
        batchedIndirectDraws=vm.native_gate.render_calls if vm.native_gate else 0,
        batchedIndexedDraws=vm.native_gate.indexed_draws if vm.native_gate else 0,
        batchedInlineBytesCalls=vm.native_gate.inline_bytes if vm.native_gate else 0,
        batchedRenderRanges=vm.native_gate.range_calls if vm.native_gate else 0,
        batchedRangeRecords=vm.native_gate.range_records if vm.native_gate else 0,
        batchedRenderBindings=vm.native_gate.render_bindings if vm.native_gate else 0,
        batchedRenderStates=vm.native_gate.render_states if vm.native_gate else 0,
        batchedAttachmentCalls=vm.native_gate.attachment_calls if vm.native_gate else 0,
        batchedPassSends=vm.native_gate.pass_calls if vm.native_gate else 0,
        batchedDirectDraws=vm.native_gate.direct_draws if vm.native_gate else 0,
        batchedFloatStates=vm.native_gate.float_sends if vm.native_gate else 0,
        batchedRenderPoolSends=vm.native_gate.render_pool_sends if vm.native_gate else 0,
        batchedEmptyPoolCloses=vm.native_gate.parent_pool_closes if vm.native_gate else 0,
        batchedTextureQueries=vm.native_gate.texture_calls if vm.native_gate else 0,
        batchedColorQueries=vm.native_gate.color_queries if vm.native_gate else 0,
        batchedVertexCalls=vm.native_gate.vertex_calls if vm.native_gate else 0,
        deferredVertexDefaults=getattr(vm.pipeline, 'deferred_vertex_defaults', 0),
        reusedBindingChecks=vm.native_gate.reused_bindings if vm.native_gate else 0,
        batchedComputeBindings=vm.native_gate.binding_calls if vm.native_gate else 0,
        batchedComputeDispatches=vm.native_gate.dispatch_calls if vm.native_gate else 0,
        batchedComputeBarriers=vm.native_gate.barrier_calls if vm.native_gate else 0,
        batchedComputeBytesCalls=vm.native_gate.compute_bytes if vm.native_gate else 0,
        batchedThreadgroupLengths=vm.native_gate.threadgroup_lengths if vm.native_gate else 0,
        **host_counters(vm), **submission_times(enc),
        queryMPS=vm.events['MPSSupportsMTLDevice'],
        computeEncoders=sum(vm.events['msg.' + name] for name in (
            'computeCommandEncoder', 'computeCommandEncoderWithDispatchType:',
            'computeCommandEncoderWithDescriptor:')),
        completedConcurrentEncoders=enc.completed_concurrent_encoders,
        completedComputeBarriers=enc.completed_compute_barriers,
        dispatches=enc.completed_dispatches,
        directInvocations=enc.direct_invocations, indirectGridDispatches=enc.indirect_grids,
        cpuEncodedIndirectDispatches=enc.indirect_dispatches,
        metalEvents=enc.event_count, eventSignals=enc.event_signals, eventWaits=enc.event_waits,
        sharedEvents=enc.shared_count, liveSharedEvents=len(enc.shared_events),
        hostEventSignals=enc.event_host_signals, hostEventWaits=enc.event_host_waits,
        eventNotifications=enc.event_notifications,
        commandQueues=enc.queues.created, backendCommandQueues=enc.queues.native_count,
        liveCommandQueues=len(enc.queues.queues), commandQueueWaits=enc.queues.waits,
        unretainedCommandBuffers=enc.queues.unretained,
        metalFences=enc.fence_count, fenceUpdates=enc.fence_updates, fenceWaits=enc.fence_waits,
        liveFences=len(enc.fences),
        draws=enc.completed_draws, presents=enc.presented, **presentation_stats(enc),
        **(dict(unwrittenDrawables=enc.unwritten_drawables) if getattr(enc, 'unwritten_drawables', 0) else {}),
        liveDrawableViews=len(enc.drawables), liveTextures=len(metal.textures),
        textureViews=metal.texture_views_created, peakTextureViews=metal.peak_texture_views,
        linearTextures=metal.linear_created, linearWritesBytes=metal.linear_written,
        inheritLinearStorage=metal.inherit_linear_storage, linearStorageOverrides=metal.linear_storage_overrides,
        linearStorageOverrideSources=metal.linear_override_sources.copy(),
        managedTextures=metal.managed_textures, synchronizedTextures=metal.synchronized_textures,
        bcTextureAllocations=getattr(metal, 'bc_textures', {}),
        bcPaddedBlits=getattr(metal, 'bc_padded_blits', 0),
        peakTextureStagingBytes=metal.managed_texture_peak, managedTextureReadbackBytes=metal.texture_downloaded_bytes,
        linearReadsBytes=metal.linear_read, linearSynchronizations=metal.linear_syncs,
        managedBuffers=metal.managed_buffers, synchronizedBuffers=metal.synchronized_buffers,
        managedUploadBytes=metal.uploaded_bytes, managedReadbackBytes=metal.downloaded_bytes,
        hashedBuffers=enc.hashed_buffers,
        **(dict(computeReplays=enc.compute_replay.results) if enc.compute_replay is not None else {}),
        **(dict(gridRunLimit=GRID_RUN_LIMIT) if enc.grid_runs else {}),
        **(dict(digestRecords=enc.digest_records,
                transferDigests=enc.transfer_log, transferDigestsTruncated=enc.transfer_log_truncated,
                dispatchDigests=enc.dispatch_log, dispatchDigestsTruncated=enc.dispatch_log_truncated)
           if enc.transfer_log is not None else {}),
        managedSha256=enc.readback_hash.hexdigest() if enc.hashed_buffers else None,
        peakStagingBytes=metal.managed_peak, diskCacheHits=sum(bool(r.get('diskCacheHit')) for r in vm.compilations),
        noCopyBuffers=metal.no_copy_buffers, peakBufferBytes=metal.buffer_peak,
        peakDeviceLocalSharedBytes=(metal.local_shared_peak
                                    if hasattr(metal.lib, 'rm_buffer_device_local') else None),
        deviceLocalRestoreBytes=metal.local_restore_bytes,
        mirroredBuffers=metal.shadow_count, mirroredUploadBytes=metal.shadow_upload,
        mirroredDownloadBytes=metal.shadow_download,
        peakBufferHandles=metal.peak_buffer_handles,
        reusedPlacementRequirements=getattr(metal, 'reused_requirements', 0),
        peakMappedBytes=system.map_peak, heapBytes=vm.heap_size,
        **(dict(sparseReservedBytes=system.sparse.peak, sparseCommittedBytes=system.sparse.resident,
                sparseReuseMappings=system.sparse.reuse_maps, sparseReuseBytes=system.sparse.reuse_bytes,
                sparseSkippedHints=system.sparse.reuse_skipped)
           if getattr(system, 'sparse', None) else {}),
        **(dict(largestReservation=system.reserved_peak) if getattr(system, 'reserved_peak', 0) else {}),
        **(dict(streamedMountBytes=system.large_read_bytes) if getattr(system, 'large_read_bytes', 0) else {}),
        guestJitMaps=system.jit_maps, guestJitFlushes=system.jit_flushes, guestHardLinks=system.hard_links,
        guestJitBatches=system.jit_batches, guestJitFallbacks=system.jit_fallbacks,
        largeAllocations=system.large_count, largeAllocationFailures=system.large_failures,
        largestLargeRequestBytes=system.largest_request, peakLargeAllocationBytes=system.large_peak,
        forkRequests=vm.events['fork']+vm.events['vfork'],
        deniedNetworkCalls=(system.loopback.denied if getattr(system, 'loopback', None) else
                            sum(vm.events[n] for n in ('socket', 'connect', 'getaddrinfo')))
                            + vm.events['msg.sendSynchronousRequest:returningResponse:error:'],
        **(dict(guestLoopback=system.loopback.stats()) if getattr(system, 'loopback', None) else {}),
        execRequests=vm.events['execv']+vm.events['execvp'], waits=vm.events['waitpid']+vm.events['wait'],
        childExitCodes=system.child_codes, outputBytes=len(vm.stdout), errorBytes=len(vm.stderr),
    )


def metal_failure(reason):
    """Only fixed labels can reach the report, even with guest-controlled input."""
    for label in ('HandleUse', 'Lowering(Access)', 'UnsupportedIntrinsic', 'TextureOverBuffer',
                  'BufferTextureLayout', 'TextureFormat', 'TextureUsage', 'TextureSize',
                  'DescriptorSet', 'DeviceLost', 'DEVICE_LOST', 'OutOfDeviceMemory',
                  'OUT_OF_DEVICE_MEMORY', 'OUT_OF_HOST_MEMORY', 'IndicesNotGranted',
                  'TextureIndex', 'ShaderValidation', 'Vulkan', 'Refused', 'Unsupported'):
        if label in str(reason):
            return label
    return None


def failure(vm, exc):
    """Keep reports free of arguments, host paths, environment and arbitrary guest strings."""
    info = dict(kind=type(exc).__name__)
    # Identify the failing bridge operation without storing exception text,
    # locals or a traceback. The guest can control all three.
    frame = exc.__traceback__
    bridge = Path(__file__).resolve().parent
    while frame is not None:
        code = frame.tb_frame.f_code
        module = Path(code.co_filename)
        if (module.parent == bridge and module.suffix == '.py'
                and re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_]*', module.stem)
                and code.co_name.isidentifier() and code.co_name != 'require'):
            info['operation'] = f'{module.stem}.{code.co_name}'
            info['line'] = frame.tb_lineno
        frame = frame.tb_next
    if isinstance(exc, EventLoopReady):
        info['kind'] = 'AppKitEventLoop'
    metal = getattr(vm, 'metal_abi', None)
    if vm and getattr(vm, 'pipeline_failures', None):
        info['pipelineCategory'] = metal_failure(vm.pipeline_failures[-1].get('reason')) or 'other'
    if info.get('operation') in ('runtime.checked', 'metal_device.checked'):
        info['backendCategory'] = metal_failure(exc) or 'other'
    if metal and getattr(metal, 'last_linear', None):
        info['lastLinearTexture'] = {k: v for k, v in metal.last_linear.items()
                                     if k in ('width', 'height', 'pixelFormat', 'usage',
                                              'bufferMode', 'storageMode', 'storageSource', 'pitch')
                                     and type(v) is int and 0 <= v <= 0xffffffff}
    if isinstance(exc, (ValueError, RuntimeError)) and 'execution timeout' in str(exc):
        info['kind'] = 'GuestTimeout'
    if isinstance(exc, NotImplementedError):
        name = re.fullmatch(r'(?:unresolved|import) ([_A-Za-z0-9.$]+)', str(exc))
        if name:
            info.update(kind='UnresolvedImport', symbol=name[1][:128])
    if vm is not None and vm.trace and 'symbol' not in info:
        symbol = re.fullmatch(r'unresolved ([_A-Za-z0-9.$]+) offset=-?\d+', vm.trace[-1])
        if symbol:
            info.update(kind='UnresolvedImport', symbol=symbol[1][:128])
    if (vm is not None and isinstance(exc, (NotImplementedError, ValueError)) and 'symbol' not in info
            and vm.last_selectors):
        sel = vm.last_selectors[-1]
        if re.fullmatch(r'[a-zA-Z_][a-zA-Z0-9_:]{0,159}', sel):
            info['lastSelector'] = sel
    return info


def diagnostic(exc):
    if isinstance(exc, EventLoopReady):
        return 'AppKit run loop reached. Use --mtk-frames for a single supported Metal view.'
    if isinstance(exc, OSError):
        return type(exc).__name__ + ' (check the input, guest libraries, backend and compiler)'
    if isinstance(exc, ImportError):
        return 'missing or unloadable runtime dependency, see docs/Launcher.md'
    if isinstance(exc, (ValueError, NotImplementedError, RuntimeError)) or type(exc).__name__ == 'UcError':
        msg = str(exc)
        if not re.search(r'[/\\]|[A-Za-z]:[\\/]|@|[\r\n]', msg):
            return msg[:300]
    return type(exc).__name__


def record_lines(log, data, size, encoder, start, vm=None):
    """Mark completed stdout lines regardless of guest write boundaries."""
    offset = 0
    while len(log) < 1024:
        pos = data.find(b'\n', offset)
        if pos < 0:
            break
        offset = pos + 1
        mark = dict(bytes=size-len(data)+offset, dispatches=encoder.completed_dispatches,
                    submissions=encoder.submissions, elapsedSeconds=round(time.monotonic()-start, 3))
        if hasattr(encoder, 'direct_invocations'):
            mark.update(directInvocations=encoder.direct_invocations, indirectGridDispatches=encoder.indirect_grids)
        if vm is not None:
            profile = getattr(vm.extension.threads, 'block_profile', None)
            if profile is not None:
                mark['blockProfile'] = profile.snapshot()
                mark.update(host_counters(vm))
            if hasattr(encoder, 'gpu_nanoseconds'):
                mark.update(gpuNanoseconds=encoder.gpu_nanoseconds, gpuTimedBatches=encoder.gpu_timed_batches)
            mark.update(backendSeconds=round(encoder.backend_seconds, 6), backendBatches=encoder.vulkan_submissions,
                        sleepSeconds=round(vm.extension.threads.sleep_seconds, 6),
                        guestBlockVisits=vm.extension.threads.block_visits,
                        linearTextures=vm.metal_abi.linear_created, computePipelines=vm.pipeline.compute_count)
        if getattr(encoder, 'readback_hash', None) is not None:
            # A digest copy has constant size and leaves the running hash
            # intact. No extra reads of guest or GPU memory are needed.
            mark.update(hashedBuffers=encoder.hashed_buffers, managedSha256=(
                encoder.readback_hash.hexdigest() if encoder.hashed_buffers else None))
        log.append(mark)


class LineInput:
    """Opt-in UTF-8 console input. Read only on a guest request, never ahead of a line."""
    limit = 1 << 20
    line_buffered = True

    @classmethod
    def console(cls, deadline):
        # Use a private stream so shutdown never waits for a reader that
        # holds the interpreter's stdin lock on a silent console or pipe.
        return cls(open(os.dup(sys.stdin.fileno()), 'rb'), deadline, owned=True)

    def __init__(self, source, deadline, *, owned=False):
        self.owned = owned
        self.pending = False
        self.source = source
        self.deadline = deadline
        self.buffer = b''
        self.pos = self.total = self.delivered = self.lines = 0
        self.closed = self.eof = False

    def readable(self):
        return not self.closed

    def seekable(self):
        return False

    def tell(self):
        return self.delivered

    def seek(self, *_):
        raise OSError('console is not seekable')

    def close(self):
        self.closed = True
        self.buffer = b''
        self.pos = 0
        if self.owned and not self.pending:
            self.source.close()

    def _readline(self):
        import queue
        import threading
        result = queue.Queue()
        size = self.limit-self.total+1

        def reader():
            try:
                result.put(self.source.readline(size))
            except Exception as exc:
                result.put(exc)

        self.pending = True
        threading.Thread(target=reader, daemon=True).start()
        remaining = max(0, self.deadline-time.monotonic())
        try:
            line = result.get(timeout=min(remaining, threading.TIMEOUT_MAX))
        except queue.Empty:
            raise RuntimeError('guest execution timeout') from None
        self.pending = False
        if isinstance(line, Exception):
            raise line
        return line

    def read(self, count):
        require(not self.closed and count >= 0, 'invalid console read')
        if not count or self.eof:
            return b''
        if self.pos == len(self.buffer):
            if time.monotonic() >= self.deadline:
                raise RuntimeError('guest execution timeout')
            # Use UTF-8 for both Windows consoles and redirected input.
            line = self._readline()
            if time.monotonic() >= self.deadline:
                raise RuntimeError('guest execution timeout')
            require(len(line) <= self.limit-self.total, 'standard input exceeds 1 MiB')
            if not line:
                self.eof = True
                return b''
            try:
                line.decode('utf-8')
            except UnicodeDecodeError:
                raise ValueError('expected UTF-8 console input') from None
            self.total += len(line)
            self.lines += 1
            self.buffer = line[:-2]+b'\n' if line.endswith(b'\r\n') else line
            self.pos = 0
        start = self.pos
        self.pos = min(len(self.buffer), self.pos+count)
        self.delivered += self.pos-start
        return self.buffer[start:self.pos]

    # Each read consumes at most one line and retains a partial line.
    readline = read


class Output(bytearray):
    """Show the original guest output locally. None of it goes into the report."""
    def __init__(self, sink, on_write=None):
        super().__init__()
        self.sink = sink
        self.on_write = on_write

    def extend(self, data):
        super().extend(data)
        if self.on_write:
            self.on_write(data, len(self))
        if self.sink is not None:
            self.sink.write(bytes(data))
            self.sink.flush()


class Launcher:
    def __init__(self, program, options, *, observer=None, on_progress=None):
        u, engine = load_engine(options.engine)
        import clocks
        self.program = program
        self.options = options
        # In-process validation harnesses can observe the normal launch
        # without supplying an alternate loader, resource map or execution loop.
        self.observer = observer
        self.on_progress = on_progress
        self.cancelled = False
        self.libcxx = None if options.no_libcxx or not CXX.is_file() else CXX
        self.started = time.monotonic()
        self.deadline = self.started + options.timeout
        if options.progress:
            print('Congeal | engine SHA256 ' + engine, file=sys.stderr, flush=True)
        self.report = dict(schema=1, backend='Vulkan', guestNetwork=False, processes=[],
                           engine='Unicorn ' + u.__version__, engineSha256=engine,
                           timer=time.get_clock_info('perf_counter').implementation,
                           tickNanoseconds=clocks.resolution_ns)
        self.report['guestMacOS'] = options.guest_macos
        self.msl_default = getattr(options, 'msl_default', None)
        if self.msl_default:
            self.report['defaultMSL'] = self.msl_default
        self.report['guestCPUs'] = getattr(options, 'guest_cpus', 1)
        if getattr(options, 'experimental_unified_metal', False):
            self.report['guestMemoryProfile'] = 'emulated-shared'
        if getattr(options, 'experimental_family', 0):
            self.report['experimentalFamily'] = ('Metal3Compute' if options.experimental_family == 5001
                                                 else 'Mac2Graphics' if options.experimental_family == 2002
                                                 else f'Apple{options.experimental_family}')
        if options.backend.is_file():
            with options.backend.open('rb') as binary:
                self.report['backendSha256'] = hashlib.file_digest(binary, 'sha256').hexdigest()
        self.manifest_cache = None
        self.msl_capture = None
        self.readback_capture = None
        self.replay_capture = None
        self.replay_prefixes = None
        if options.metal_manifest is not None:
            from metal_manifest import load
            self.manifest_cache = load(options.metal_manifest, options.manifest_sha256,
                                       guest_macos=options.guest_macos)
            self.report['metalManifestSha256'] = options.manifest_sha256.lower()
        if options.capture_msl is not None:
            from metal_requests import Capture
            self.msl_capture = Capture(options.capture_msl)
        if options.capture_readbacks is not None:
            from readback import ReadbackCapture
            self.readback_capture = ReadbackCapture(options.capture_readbacks)
        if options.capture_replay is not None:
            from readback import ReadbackCapture
            self.replay_capture = ReadbackCapture(options.capture_replay)
        if options.capture_replay_prefixes is not None:
            from readback import ReadbackCapture
            self.replay_prefixes = ReadbackCapture(options.capture_replay_prefixes)
        if options.replay_compute:
            self.report['computeReplay'] = dict(selectors=options.replay_compute, matches=options.replay_matches,
                                                budgetMiB=options.replay_mib)
            if options.replay_records:
                self.report['computeReplay']['compareRecords'] = True
        self.stop = None

    def libraries(self, path, image):
        preloads = getattr(self.options, 'preload_framework', ()) if path == self.program.entry else ()
        dylibs = getattr(self.options, 'preload_dylib', ()) if path == self.program.entry else ()
        modules = getattr(self.options, 'preload_module', ()) if path == self.program.entry else ()
        return self.program.libraries(path, image, self.options.library, self.libcxx, preloads, dylibs, modules)

    def run(self, path, args, pid=100, parent=None):
        from runtime import PC
        from guest_exec import GuestProcess
        options, program = self.options, self.program
        require(len(self.report['processes']) < 12 and pid < 1000000, 'guest process limit')
        require(time.monotonic() < self.deadline, 'guest execution timeout')
        record = dict(pid=pid, parent=parent.pid if parent else None)
        self.report['processes'].append(record)
        vm = shader_cache = captures = None
        start = time.monotonic()
        try:
            image = program.image(path)
            libraries = self.libraries(path, image)
            record.update(describe(image, libraries))
            if libraries:
                record['linkedSha256'] = [library.sha256 for library in libraries]
            if args and len(self.report['processes']) == 1:
                used = {lib.path.name for lib in libraries}
                require(all(p.name in used for p in options.library), 'unmatched --library')
            cwd = parent.cwd if parent else posixpath.dirname(path)
            resources = program.files | getattr(options, 'inputs', {})
            system = GuestProcess(cwd, resources, run_child=self.run if program.bundle else None,
                                  pid=pid, ppid=parent.pid if parent else 1, timed_slices=True)
            system.macos_version = (int(options.guest_macos.split('.')[0]), 0, 0)
            system.bundle, system.bundle_info = program.bundle, program.info
            system.thread_start_ns = time.thread_time_ns()
            system.native_imports = options.native_imports
            system.parallel_caller = (getattr(options, 'shared_workers', False)
                                      and not getattr(options, 'python_worker_pool', False))
            system.guest_jit = getattr(options, 'guest_jit', False)
            if getattr(options, 'guest_loopback', False):
                from local_streams import Loopback
                system.loopback = Loopback(system)
            system.guest_cpus = self.report['guestCPUs']
            system.experimental_family = getattr(options, 'experimental_family', 0)
            system.emulated_unified = getattr(options, 'experimental_unified_metal', False)
            system.executable = path
            if libraries:
                virtual = {file: guest for guest, file in program.files.items()}
                system.image_paths = {item.image: virtual[item.path] for item in libraries if item.path in virtual}
            if not parent:
                system.env.update(getattr(options, 'guest_variables', {}))
            if not parent and getattr(options, 'key_tap', None):
                system.key_events = key_events(options.key_tap)
                system.keys_sent = 0
            system.preloads = {item.preload: item.image for item in libraries if item.preload}
            embedded = sum(path.endswith('.dylib') for path in system.preloads)
            if embedded:
                record['preloadedDylibs'] = embedded
            modules = sum(path.endswith('.so') for path in system.preloads)
            if modules:
                record['preloadedModules'] = modules
            if len(system.preloads) > embedded+modules:
                record['preloadedFrameworks'] = len(system.preloads) - embedded - modules
            saves = not parent and (getattr(options, 'import_save', None) or getattr(options, 'export_save', None))
            preferences = not parent and (getattr(options, 'import_defaults', None)
                                          or getattr(options, 'export_defaults', None))
            if preferences or saves:
                import guest_defaults
                domain = guest_defaults.application(record['arm64Sha256'], program.info)
            if saves:
                import guest_save
                if options.import_save:
                    record['importedSave'] = guest_save.restore(system, domain, options.import_save)
            if preferences:
                system.user_defaults = {}
                if options.import_defaults:
                    system.user_defaults, record['importedDefaults'] = guest_defaults.read(
                        options.import_defaults, domain)
            if not parent and getattr(options, 'godot_shader_cache', None):
                from shader_cache import ShaderCache
                identity = [record['arm64Sha256'], record.get('linkedSha256', []),
                            self.report.get('backendSha256'), options.gpu, options.guest_macos,
                            system.experimental_family, options.msl23]
                if self.msl_default:
                    identity.append(['defaultMSL', self.msl_default, self.report['metalManifestSha256']])
                if getattr(options, 'guest_variables', None):
                    identity.append(sorted(options.guest_variables.items()))
                shader_cache = ShaderCache(options.godot_shader_cache, json.dumps(identity).encode())
                shader_cache.load(system)
                record['godotShaderCache'] = shader_cache.stats
            system.map_limit = getattr(options, 'map_mib', 3072) << 20
            if getattr(options, 'reserve_gib', 0):
                from reserved_vm import SparseVM
                system.sparse = SparseVM(system, options.reserve_gib << 30,
                                         prepare_reuse=getattr(options, 'shared_workers', False))
            if system.map_limit > 3 << 30:
                system.map_end = 0x800000000
                system.file_map_limit = min(system.map_limit, 4 << 30)
            system.vm_region_limit = getattr(options, 'vm_region_mib', 512) << 20
            system.large_limit = options.large_mib << 20
            if parent:
                system.files = parent.files
                system.inodes, system.inode_ids = parent.inodes, parent.inode_ids
                system.directory_modes = parent.directory_modes
                system.env = parent.env.copy()
                system.dirs = parent.dirs
            vm = open_guest(program.files[path], system, libraries=libraries, image=image,
                            frameworks=True, gpu=options.gpu, backend=options.backend, timeout=options.timeout,
                            deadline=self.deadline, msl_ceiling=0x20003 if options.msl23 else None,
                            retry=options.retry_optimization)
            if system.sparse:
                system.sparse.attach(vm.uc)
            if not parent and getattr(options, 'stdin_file', None):
                system.feed_stdin(options.stdin_data)
            if not parent and getattr(options, 'stdin_lines', False):
                system.set_stdin(LineInput.console(self.deadline))
            vm.encoder.relaxed_debug_groups = getattr(options, 'relaxed_debug_groups', False)
            if self.observer is None:
                from slice_clock import link_text
                vm.text_regions = link_text(vm.uc, ((s.address, (s.size+4095) & ~4095)
                                                    for s in vm.image.segments if s.prot == 5))
            if self.msl_default:
                major, minor = map(int, self.msl_default.split('.'))
                vm.msl_default = (major << 16) | minor
            vm.manifest_cache = self.manifest_cache
            vm.msl_capture = self.msl_capture
            vm.pipeline.cache_capacity = options.compute_cache_size
            shared = getattr(options, 'shared_workers', False)
            python_pool = getattr(options, 'python_worker_pool', False)
            require(not python_pool or shared, '--python-worker-pool requires --shared-workers')
            if shared:
                require(options.parallel_workers > 1 and vm.native_gate and vm.native_gate.inline,
                        'shared workers require --parallel-workers 2 or more and --native-imports')
            if getattr(options, 'parallel_workers', 1) > 1:
                from parallel import Parallel
                require(not options.profile_blocks and self.observer is None,
                        'parallel execution is incompatible with block or instruction tracing')
                system.threads.parallel = Parallel(options.parallel_workers, shared=shared,
                                                   native=not python_pool)
                if shared and not python_pool:
                    from metal_jobs import MetalJobs
                    system.threads.metal_jobs = MetalJobs(system.threads)
            if options.profile_blocks:
                from slice_clock import BlockProfile
                jit = (system.jit_ranges, system.mapped) if system.guest_jit else None
                system.threads.block_profile = BlockProfile(vm.image, classes=self.cpu_classes, jit=jit)
            if vm.native_gate:
                with Path(vm.native_gate.dll._name).open('rb') as binary:
                    digest = hashlib.file_digest(binary, 'sha256').hexdigest()
                require(self.report.setdefault('nativeImportsSha256', digest) == digest,
                        'import bridge changed during execution')

            def checkpoint(data, size):
                # Trace only byte positions and counters. Local harnesses
                # can correlate lines without publishing guest stdout.
                if b'\n' in data:
                    record_lines(record.setdefault('checkpoints', []), data, size, vm.encoder, start, vm)

            vm.stdout = Output(None if options.quiet else sys.stdout.buffer,
                               checkpoint if options.checkpoints else None)
            vm.stderr = Output(None if options.quiet else sys.stderr.buffer)
            if options.digest_readbacks or options.digest_transfers or options.digest_records or options.grid_runs:
                vm.encoder.readback_hash = hashlib.sha256()
            if options.digest_transfers or options.digest_records or options.grid_runs:
                vm.encoder.transfer_log = []
                vm.encoder.digest_records = options.digest_records
                vm.encoder.readback_capture = self.readback_capture
                vm.encoder.grid_runs = options.grid_runs
                vm.trace_launches = True
            if options.replay_compute:
                from compute_replay import Selection
                vm.encoder.compute_replay = Selection(options.replay_compute, options.replay_matches,
                                                      self.replay_capture, options.replay_mib,
                                                      records=options.replay_records, prefixes=self.replay_prefixes)
            if options.progress:
                def progress():
                    enc = vm.encoder
                    live = sum(not t.exited for t in system.threads.threads.values())
                    if self.on_progress:
                        metal, pipelines = vm.metal_abi, vm.pipeline
                        loaded = metal.file_libraries + metal.data_libraries
                        loaded += sum(bool(x['accepted']) for x in vm.compilations)
                        workers = getattr(system.threads, 'parallel', None)
                        if not self.on_progress(dict(threads=live, frames=enc.presented,
                                                     parallel=workers.report() if workers else {},
                                                     guestCPUs=system.guest_cpus,
                                                     guestBlockVisits=system.threads.block_visits,
                                                     hostThreadNanoseconds=time.thread_time_ns()-system.thread_start_ns,
                                                     gpuNanoseconds=enc.gpu_nanoseconds,
                                                     gpuTimedBatches=enc.gpu_timed_batches,
                                                     backendBatches=enc.vulkan_submissions, waitNanoseconds=enc.wait_ns,
                                                     **presentation_stats(enc),
                                                     draws=enc.completed_draws, dispatches=enc.completed_dispatches,
                                                     mappedMiB=system.map_live >> 20, libraries=loaded,
                                                     pipelines=pipelines.render_creates + pipelines.compute_count)):
                            self.cancelled = True
                            raise PreviewClosed()
                    pc = vm.uc.reg_read(PC)
                    # Only offsets within an executable guest segment can
                    # be printed. Native addresses never enter diagnostics.
                    where = next((f'image {i}+0x{pc-im.base:x}' for i, im in
                                  enumerate(getattr(vm.image, 'images', [vm.image]))
                                  if any(s.prot & 4 and s.address <= pc < s.address+s.size
                                         for s in im.segments)), 'guest service')
                    print(f'Congeal | pid {pid} | {time.monotonic() - start:.1f}s | '
                          f'{live} threads | {sum(vm.events.values())} events | '
                          f'{enc.completed_dispatches} dispatches | {enc.completed_draws} draws | '
                          f'{enc.backend_seconds:.2f}s backend | {system.threads.sleep_seconds:.2f}s sleep | '
                          f'{system.map_live >> 20} MiB mapped | {vm.metal_abi.buffer_bytes >> 20} MiB buffers | '
                          f'{where} | {enc.direct_invocations} direct threads | '
                          f'{vm.metal_abi.linear_created} linear textures | '
                          f'{system.threads.block_visits} guest block visits | '
                          f'{enc.gpu_nanoseconds / 1e9:.4f}s GPU ({enc.gpu_timed_batches}/{enc.vulkan_submissions})',
                          file=sys.stderr, flush=True)
                    return options.progress
                system.threads.progress = progress
            vm.metal_abi.mapping_top = system.map_end
            vm.metal_abi.max_buffer = min(2 << 30, options.buffer_mib << 20)
            vm.metal_abi.buffer_limit = options.buffer_mib << 20
            vm.metal_abi.texture_limit = 1 << 30
            vm.metal_abi.texture_handle_limit = options.texture_handles
            vm.metal_abi.buffer_handle_limit = options.buffer_handles
            vm.metal_abi.heap_limit = getattr(options, 'metal_heap_mib', 1024) << 20
            vm.metal_abi.inherit_linear_storage = options.inherit_linear_storage
            finish_capture = None
            if not parent and getattr(options, 'capture_frames', None):
                if getattr(options, 'capture_last', 0):
                    vm.encoder.on_present, finish_capture = tail_capture(
                        options.capture_frames, options.capture_last, record, started=start)
                else:
                    if getattr(options, 'shared_workers', False) and getattr(options, 'swapchain', False):
                        captures = CaptureWriter()
                        finish_capture = system.finish_capture = captures.finish
                    vm.encoder.on_present = frame_capture(options.capture_frames, options.capture_at, record,
                                                          started=start, writer=captures)
            limit = 0 if parent else getattr(options, 'stop_after_present', 0)
            images = () if parent else getattr(options, 'stop_after_png', ())
            if limit or images:
                vm.encoder.on_present = limit_presentations(vm, limit, vm.encoder.on_present, images)
            if not parent and getattr(options, 'swapchain', False):
                from drawable_preview import DrawablePreview
                preview = DrawablePreview(vm, record, options.capture_at, read_all=bool(options.frame),
                                          keyboard=not options.key_tap)
                system.drawable_preview = preview
                system.threads.prefer_main = getattr(options, 'prefer_main_thread', False)
                vm.encoder.present_gpu = preview.present_gpu
            if self.observer is not None:
                self.observer.started(vm)
            limited = False
            try:
                code = vm.main(args) & 255
            except PresentLimit:
                if images:
                    require(vm.encoder.presented > 0 and pngs_ready(system, images), 'unexpected PNG boundary')
                    record['pngLimit'] = vm.encoder.presented
                else:
                    require(limit and vm.encoder.presented == limit, 'unexpected presentation limit')
                    record['presentLimit'] = limit
                limited = True
                code = 0
            except EventLoopReady:
                if not options.mtk_frames or parent:
                    raise
                from mtk_frames import FrameLoop
                work_items = 1 if options.mtk_work_items is None else options.mtk_work_items
                record['viewCapture'] = FrameLoop(vm).run(options.mtk_frames, options.mtk_window, work_items)
                limited = True
                code = 0
            require(not limit or limited, 'guest exited before presentation limit')
            require(not images or limited, 'guest exited before PNG boundary')
            require(parent or not options.mtk_frames or limited, 'guest exited before reaching the AppKit loop')
            system.check_exit()
            if hasattr(system, 'drawable_preview') and code == 0:
                require(record['swapchain']['frames'] == vm.encoder.presented > 0,
                        'no completed Vulkan presentations')
            if not parent and finish_capture:
                finish_capture()
            if images:
                record['capturedPNGs'] = export_pngs(system, images)
            if not parent and not limited and code == 0 and getattr(options, 'export_png', None):
                exported = export_pngs(system, options.export_png)
                if len(exported) == 1:
                    record['exportedPNG'] = exported[0]
                else:
                    record['exportedPNGs'] = exported
            if not parent and not limited and code == 0 and getattr(options, 'export_data', None):
                record['exportedData'] = export_data(system, *options.export_data)
            if self.observer is not None:
                self.observer.finished(vm, None if limited else code)
            if vm.encoder.frame:
                data = vm.encoder.frame
                record['frameSha256'] = hashlib.sha256(data).hexdigest()
                if options.frame:
                    from PIL import Image
                    dims = (vm.encoder.last['width'], vm.encoder.last['height'])
                    Image.frombytes('RGBA', dims, data, 'raw', 'BGRA').save(options.frame, format='PNG')
            if not limited:
                if saves and options.export_save and code == 0:
                    record['exportedSave'] = guest_save.export(system, domain, *options.export_save)
                if preferences and options.export_defaults and code == 0:
                    record['exportedDefaults'] = guest_defaults.write(
                        options.export_defaults, domain, system.user_defaults)
                record['exitCode'] = code
            return code
        except PreviewClosed:
            if saves and options.export_save:
                record['exportedSave'] = guest_save.export(system, domain, *options.export_save)
            if preferences and options.export_defaults:
                record['exportedDefaults'] = guest_defaults.write(
                    options.export_defaults, domain, system.user_defaults)
            record['closedBy'] = 'launcher' if self.cancelled else 'host'
            raise
        except Exception as exc:
            if self.stop is None:
                self.stop = failure(vm, exc)
                record['stop'] = self.stop
            else:
                record['stop'] = dict(kind='ChildStopped')
            raise
        finally:
            if captures:
                captures.close()
            if vm is not None:
                if getattr(system.threads, 'parallel', None):
                    system.threads.parallel.close()
                record.update(counters(vm))
                if isinstance(getattr(vm, 'stdin_stream', None), LineInput):
                    record['consoleLines'] = vm.stdin_stream.lines
                    record['consoleBytes'] = vm.stdin_stream.delivered
                    vm.stdin_stream.close()
                if hasattr(system, 'keys_sent'):
                    record['keyEventsSent'] = system.keys_sent
                    record['keyEventsPending'] = len(system.key_events)
                try:
                    if shader_cache is not None:
                        shader_cache.save(system)
                finally:
                    vm.close()
            record['elapsedSeconds'] = round(time.monotonic()-start, 3)

    def execute(self, args):
        try:
            from host_cpu import high_qos, placement
            workers = self.options.parallel_workers if getattr(self.options, 'shared_workers', False) else 1
            with (placement(self.options.prefer_performance_cores, self.options.profile_blocks,
                            workers=workers) as (policy, classes),
                  high_qos(self.options.high_qos) as qos):
                if qos is not None:
                    self.report['highQoS'] = qos
                self.cpu_classes = classes
                if policy is not None:
                    self.report['cpuPlacement'] = policy
                code = self.run(self.program.entry, [self.program.entry, *args])
            if getattr(self.options, 'stop_after_png', ()):
                self.report['status'] = 'png-limit'
                print('Congeal | PNG boundary reached |', self.report['processes'][0]['pngLimit'],
                      'application presentations', file=sys.stderr)
            elif getattr(self.options, 'stop_after_present', 0):
                self.report['status'] = 'frame-limit'
                print('Congeal | frame limit reached |', self.options.stop_after_present,
                      'application presentations', file=sys.stderr)
            elif self.options.mtk_frames:
                capture = self.report['processes'][0]['viewCapture']
                closed = capture.get('closedBy')
                self.report['status'] = 'window-closed' if closed else 'frame-limit'
                message = 'window closed by ' + closed if closed else 'frame limit reached'
                print('Congeal |', message, '|', capture['frames'], 'MTKView frames', file=sys.stderr)
            else:
                self.report['exitCode'] = code
                self.report['status'] = 'guest-exited'
            return code
        except PreviewClosed:
            self.report['status'] = 'cancelled' if self.cancelled else 'window-closed'
            print('Congeal |', 'stopped by launcher' if self.cancelled else 'Vulkan preview closed by host',
                  file=sys.stderr)
            return 0
        except Exception as exc:
            self.report['status'] = 'blocked'
            self.report['stop'] = self.stop or failure(None, exc)
            text = diagnostic(exc)
            if self.stop and 'symbol' in self.stop:
                text = 'unresolved guest import ' + self.stop['symbol']
            print('Congeal stopped at ' + text, file=sys.stderr)
            return 124 if self.stop and self.stop['kind'] == 'GuestTimeout' else 125
        finally:
            self.report['elapsedSeconds'] = round(time.monotonic()-self.started, 3)
            if self.readback_capture is not None:
                self.report['readbackCapture'] = self.readback_capture.summary()
            if self.replay_capture is not None:
                self.report['replayCapture'] = self.replay_capture.summary()
            if self.replay_prefixes is not None:
                self.report['replayPrefixCapture'] = self.replay_prefixes.summary()
            if self.msl_capture is not None:
                summary = self.report['metalCapture'] = self.msl_capture.finish()
                if not self.options.quiet:
                    print('Congeal | captured', summary['requests'], 'Metal requests | SHA256',
                          summary['sha256'], file=sys.stderr)
            for item in self.report['processes']:
                if item.get('deviceRequests') or item.get('deviceEnumerations'):
                    print('Congeal | %s | %d submissions | %d dispatches | %d draws | %d presents' % (
                        item['device'] or 'no adapter', item['submissions'], item['dispatches'],
                        item['draws'], item['presents']), file=sys.stderr)
            if self.options.report:
                # Avoid building a second, indented copy of a long grid trace
                # while all guest allocations are still live.
                with self.options.report.open('w', encoding='utf-8') as out:
                    json.dump(self.report, out, indent=None if self.options.grid_runs else 2)
                    out.write('\n')


def execution_options(command):
    backend_option(command)
    command.add_argument('--engine', type=Path, help='trusted directory containing an alternate unicorn.dll')
    command.add_argument('--gpu', default='', help='Vulkan index (0-15) or name substring, default prefers discrete GPU')
    command.add_argument('--high-qos', action='store_true',
                         help='request Windows HighQoS on the emulation thread for this run only')
    command.add_argument('--prefer-performance-cores', action='store_true',
                         help='request the fastest Windows CPU class for the current guest execution thread')


def backend_option(command):
    command.add_argument('--backend', type=Path, default=BACKEND, help='path to a trusted Congeal Vulkan DLL')


def check_png_path(guest):
    require(guest.startswith('/tmp/') and posixpath.normpath(guest) == guest and
            not any(ch in guest for ch in ('\\', ':', '\0')) and guest.lower().endswith('.png'),
            'expected an absolute PNG path in the guest temporary directory')


def check_data_path(guest, output):
    require(guest.startswith('/tmp/') and posixpath.normpath(guest) == guest
            and not any(ch in guest for ch in ('\\', ':', '\0')), 'expected a guest data path under /tmp')
    suffix = posixpath.splitext(guest)[1].lower()
    require(suffix in ('.blend', '.kld', '.bin') and suffix == output.suffix.lower()
            and ':' not in output.name and not reserved_name(output.name), 'unsupported data export extension or name')


def export_data(system, guest, output):
    """Copy a bounded, closed virtual file. Never interpret a guest path as a host path."""
    from memory_file import MAX_SIZE
    check_data_path(guest, output)
    data = system.files.get(guest)
    require(data and len(data) <= MAX_SIZE and not guest_writer_open(system, guest),
            'missing, empty, oversized or writable guest data')
    with output.open('xb') as stream:
        stream.write(data)
    return dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())


def pngs_ready(system, images):
    return all(system.files.get(path) and not guest_writer_open(system, path) for path, _ in images)


def guest_png(system, guest):
    from io import BytesIO
    from PIL import Image
    check_png_path(guest)
    require(not guest_writer_open(system, guest), 'guest PNG still open for writing')
    data = system.files.get(guest)
    require(data and len(data) <= 128 << 20 and data.startswith(b'\x89PNG\r\n\x1a\n'),
            'missing or invalid guest PNG')
    with Image.open(BytesIO(data), formats=['PNG']) as image:
        width, height = image.size
        require(width*height <= 32 << 20 and not image.is_animated, 'unsupported guest PNG size or animation')
        image.verify()
    with Image.open(BytesIO(data), formats=['PNG']) as image:
        image.load()
    return data, dict(width=width, height=height, bytes=len(data), sha256=hashlib.sha256(data).hexdigest())


def export_pngs(system, images):
    """Validate every image first. Only the host caller chooses output names."""
    checked = [guest_png(system, source) for source, _ in images]
    for (_, output), (data, _) in zip(images, checked):
        with output.open('xb') as stream:
            stream.write(data)
    return [meta for _, meta in checked]


def export_png(system, guest, output):
    """Copy one closed virtual PNG to a caller-selected new file."""
    return export_pngs(system, [(guest, output)])[0]


def limit_presentations(vm, limit, capture, images=()):
    """Stop at a completed presentation, after capture and before another guest instruction."""
    def observe(frame, raw):
        if capture:
            capture(frame, raw)
        if frame['presented'] == limit or (images and pngs_ready(vm.extension, images)):
            # Yield out of Unicorn first, so the active host command can finish
            # and the native import bridge can flush its per-slice counters.
            vm.extension.threads.present_limit_reached = True
            vm.uc.emu_stop()
    return observe


def tail_capture(folder, count, info, *, started=None):
    """Retain the last completed drawables for applications with variable frame counts."""
    from collections import deque
    require(1 <= count <= 32, 'invalid capture tail length')
    tail = deque()
    total = 0

    def remember(frame, raw):
        nonlocal total
        w, h = frame['width'], frame['height']
        require(raw is not None and len(raw) == w*h*4 and 0 < w <= 8192 and 0 < h <= 8192,
                'frame capture needs BGRA8 pixels')
        if len(tail) == count:
            total -= len(tail.popleft()[1])
        total += len(raw)
        require(total <= 256 << 20, 'frame capture budget exceeded')
        stamp = None if started is None else round(time.monotonic()-started, 6)
        tail.append((dict(presented=frame['presented'], width=w, height=h), bytes(raw), stamp))

    def finish():
        save = frame_capture(folder, [item[0]['presented'] for item in tail], info)
        while tail:
            frame, raw, stamp = tail.popleft()
            save(frame, raw)
            if stamp is not None:
                info['capturedFrames'][-1]['elapsedSeconds'] = stamp

    return remember, finish


class CaptureWriter:
    """Compress at most one immutable frame while the guest continues."""

    def __init__(self):
        from concurrent.futures import ThreadPoolExecutor
        self.pool = ThreadPoolExecutor(1, thread_name_prefix='capture')
        self.job = None

    def submit(self, write, pixels, rows):
        self.finish()
        self.job = self.pool.submit(write, bytes(pixels)), rows

    def finish(self):
        if self.job is not None:
            (future, rows), self.job = self.job, None
            rows.append(future.result())

    def close(self):
        self.pool.shutdown(wait=True)


def frame_capture(folder, numbers, info, *, started=None, writer=None):
    """Capture completed drawables only. Filenames never depend on guest data."""
    from capture_directory import new_directory
    from PIL import Image
    root = new_directory(folder)
    selected = set(numbers)
    info['capturedFrames'] = rows = []
    total = 0

    def save(frame, raw):
        nonlocal total
        n = frame['presented']
        if n not in selected:
            return
        # Sample before compressing the current frame. These are observer
        # times, not monitor timestamps or guest-visible clock adjustments.
        stamp = {} if started is None else dict(elapsedSeconds=round(time.monotonic()-started, 6))
        w, h = frame['width'], frame['height']
        require(raw is not None and len(raw) == w*h*4 and 0 < w <= 8192 and 0 < h <= 8192,
                'frame capture needs BGRA8 pixels')
        total += len(raw)
        require(total <= 256 << 20, 'frame capture budget exceeded')
        def write(pixels):
            with (root/f'frame-{n:06d}.png').open('xb') as f:
                Image.frombytes('RGBA', (w, h), pixels, 'raw', 'BGRA').save(f, format='PNG')
            return dict(present=n, width=w, height=h, sha256=hashlib.sha256(pixels).hexdigest(), **stamp)

        if writer is None:
            rows.append(write(raw))
        else:
            writer.submit(write, raw, rows)
        selected.remove(n)

    return save


def guest_environment(values):
    """Opt-in guest values only. Never import the invoking process environment."""
    require(len(values) <= 64, 'too many guest variables')
    result = {}
    for pair in values:
        key, eq, value = pair.partition('=')
        require(eq and re.fullmatch('[A-Za-z_][A-Za-z0-9_]{0,126}', key)
                and '\0' not in value and len(value.encode()) <= 4096, 'invalid guest variable')
        require(key not in result and key not in ('HOME', 'TMPDIR', 'LANG'), 'duplicate or reserved guest variable')
        result[key] = value
    return result


def key_events(taps):
    """Expand unmodified keys into down/up pairs at presentation boundaries."""
    keys = {'return': (36, '\r'), 'tab': (48, '\t'), 'space': (49, ' '), 'escape': (53, '\x1b'),
            'left': (123, '\uf702'), 'right': (124, '\uf703'),
            'up': (126, '\uf700'), 'down': (125, '\uf701')}
    from keycodes import ANSI
    keys.update((text, (code, text)) for text, code in ANSI.items())
    require(len(taps) <= 128, 'too many key taps')
    events = []
    for tap in taps:
        stamp, _, key = tap.lower().partition(':')
        require(re.fullmatch('[0-9]{1,6}(-[0-9]{1,6})?', stamp) and key in keys,
                'expected PRESENT:KEY or DOWN-UP:KEY')
        first, _, last = stamp.partition('-')
        start = int(first)
        end = int(last) if last else start+1
        require(start < end and (not events or start > events[-1][0]), 'overlapping or unordered key taps')
        code, text = keys[key]
        events.extend([(start, True, code, text), (end, False, code, text)])
    return events


def parser():
    p = argparse.ArgumentParser(prog='congeal',
        description='Inspect or run trusted macOS ARM64 command-line programs on Windows x64.')
    commands = p.add_subparsers(required=True, dest='command')
    backend_option(commands.add_parser('devices', help='list available Vulkan adapters'))
    execution_options(commands.add_parser('doctor', help='check host tools, execute two ARM64 instructions and open a GPU'))
    for name in ('inspect', 'run'):
        c = commands.add_parser(name, help='inspect a Mach-O without executing it' if name == 'inspect'
                                 else 'start a guest, passing app arguments after --')
        c.add_argument('program', type=Path, help='app bundle or ARM64 executable')
        entry = c.add_mutually_exclusive_group()
        entry.add_argument('--entry', help='bundle binary relative to Contents, e.g. MacOS/MyTool')
        entry.add_argument('--cli', action='store_true',
                           help='select a unique, same-name ARM64 companion in Resources or Helpers')
        c.add_argument('--library', action='append', default=[], type=Path,
                       help='explicit guest dependency, repeatable')
        c.add_argument('--preload-framework', action='append', default=[], metavar='FRAMEWORK',
                       help='preload a flat Frameworks/<name>.framework under Contents, repeatable')
        c.add_argument('--preload-dylib', action='append', default=[], metavar='DYLIB',
                       help='preload a Frameworks/<name>.dylib under Contents for guest dlopen, repeatable')
        c.add_argument('--preload-module', action='append', default=[], metavar='MODULE',
                       help='preload an embedded arm64 MH_BUNDLE .so under Contents, repeatable')
        c.add_argument('--no-libcxx', action='store_true', help='skip the locally built guest libc++')
        if name == 'run':
            execution_options(c)
            stdin = c.add_mutually_exclusive_group()
            stdin.add_argument('--stdin-file', type=Path, metavar='FILE',
                               help='feed a regular file up to 1 MiB to guest stdin without mounting it')
            stdin.add_argument('--stdin-lines', action='store_true',
                               help='read UTF-8 lines on demand from standard input, up to 1 MiB in total')
            c.add_argument('--guest-loopback', action='store_true',
                           help='enable in-memory IPv4 loopback within each process, without host networking')
            c.add_argument('--import-save', type=Path, metavar='CGSAVE',
                           help='restore one private guest Application Support file from a trusted snapshot')
            c.add_argument('--export-save', nargs=2, metavar=('BASENAME', 'CGSAVE'),
                           help='save one closed guest Application Support file by unique name on exit 0 or window close')
            c.add_argument('--import-defaults', type=Path, metavar='JSON',
                           help='restore an explicit NSUserDefaults snapshot for this application')
            c.add_argument('--export-defaults', type=Path, metavar='JSON',
                           help='write private NSUserDefaults to a new file on exit 0 or window close')
            c.add_argument('--guest-jit', action='store_true',
                           help='enable guest-only ARM64 MAP_JIT with per-thread write/execute switching')
            c.add_argument('--guest-env', action='append', default=[], metavar='NAME=VALUE',
                           help='set an explicit guest-only variable, repeatable (no host inheritance)')
            c.add_argument('--font', type=Path, action='append', default=[], metavar='FILE',
                           help='read-only .ttf, .otf or .ttc in /System/Library/Fonts/Supplemental, repeatable')
            c.add_argument('--input', type=Path, action='append', default=[], metavar='FILE',
                           help='read-only data at /Inputs/<filename>, repeatable')
            c.add_argument('--key-tap', action='append', default=[], metavar='PRESENT:KEY',
                           help='send Return, Tab, Space, Escape, a letter, digit or arrow to the guest AppKit view '
                                'after a presentation, release after the next or use DOWN-UP:KEY')
            c.add_argument('--godot-shader-cache', type=Path, metavar='DIR',
                           help='retain only Godot Metal shader variants across runs in a trusted local directory')
            c.add_argument('--timeout', type=int, default=900, help='shared guest execution budget in seconds')
            c.add_argument('--progress', type=int, default=0, metavar='SECONDS',
                           help='print cumulative counters to stderr periodically (0 disables)')
            c.add_argument('--metal-heap-mib', type=int, default=1024, help='Metal resource heap budget in MiB')
            c.add_argument('--buffer-mib', type=int, default=2048, help='Metal buffer budget in MiB')
            c.add_argument('--map-mib', type=int, default=3072,
                           help='total guest mmap and vm_allocate budget in MiB (default 3072)')
            c.add_argument('--reserve-gib', type=int, default=0,
                           help='sparse MAP_NORESERVE address budget in GiB (resident pages use --map-mib)')
            c.add_argument('--vm-region-mib', type=int, default=512,
                           help='largest private Darwin vm_allocate region in MiB (default 512)')
            c.add_argument('--large-mib', type=int, default=3072,
                           help='separate guest malloc budget for requests above 512 MiB (default 3072)')
            c.add_argument('--buffer-handles', type=int, default=2048,
                           help='maximum live Metal buffers, independent of the byte budget')
            c.add_argument('--texture-handles', type=int, default=1024,
                           help='maximum live textures plus views (default 1024)')
            c.add_argument('--guest-cpus', type=int, choices=range(1, 9), default=1,
                           help='logical CPUs reported to guest worker pools (default 1)')
            c.add_argument('--parallel-workers', type=int, choices=range(1, 9), default=1,
                           help='experimental host workers for independent ARM64 slices (default 1, cooperative)')
            c.add_argument('--python-worker-pool', action='store_true',
                           help='compare shared execution using the Python thread pool')
            c.add_argument('--shared-workers', action='store_true',
                           help='experimental common RAM for timed CPU groups with native imports')
            c.add_argument('--guest-macos', choices=('13.0', '14.0'), default='13.0',
                           help='version for guest availability checks and NSProcessInfo (default 13.0)')
            c.add_argument('--experimental-family', type=int, choices=(1, 4, 7, 2002, 5001), default=0,
                           help='opt in to a partial family after Vulkan checks (Apple 1/4/7, Mac 2 graphics or Metal 3 '
                                'SIMD32 compute selection only, no BF16 or matrix support)')
            c.add_argument('--experimental-unified-metal', action='store_true',
                           help='expose an emulated Apple Metal device using guest mapped shared buffers')
            c.add_argument('--msl23', action='store_true', help='opt in to an MSL 2.3 language ceiling')
            c.add_argument('--msl-default', choices=('3.0', '3.1'),
                           help='language for unspecified MSL requests with an exact offline manifest')
            c.add_argument('--relaxed-debug-groups', action='store_true',
                           help='count unmatched Metal debug markers instead of stopping at a nesting error')
            c.add_argument('--swapchain', action='store_true',
                           help='present one app-driven CAMetalLayer via Win32 Vulkan, read only requested frames')
            c.add_argument('--prefer-main-thread', action='store_true',
                           help='favor the guest window thread during CPU-heavy background work with --swapchain')
            c.add_argument('--stop-after-present', type=int, default=0, metavar='COUNT',
                           help='stop after COUNT completed app-driven drawables, without claiming guest exit')
            c.add_argument('--mtk-frames', type=int, default=0, metavar='COUNT',
                           help='capture a bounded MTKView delegate loop after NSApplication.run')
            c.add_argument('--mtk-window', action='store_true',
                           help='display --mtk-frames in an interactive Win32 preview')
            c.add_argument('--mtk-work-items', type=int, metavar='N',
                           help='run up to N Swift worker blocks between draws (0 to 64, default 1)')
            c.add_argument('--capture-msl', type=Path, metavar='NEW_DIR',
                           help='save private source bytes and macro definitions for offline compilation')
            c.add_argument('--metal-manifest', type=Path, help='resolve MSL only from a trusted offline manifest')
            c.add_argument('--manifest-sha256', help='expected digest of the selected Metal manifest')
            c.add_argument('--retry-optimization', action='store_true', help='retry failed pipelines at other optimization levels')
            c.add_argument('--quiet', action='store_true', help='suppress guest console text')
            c.add_argument('--native-imports', action='store_true',
                           help='opt in to native scalar math and allocation and Objective-C register transfers')
            c.add_argument('--inherit-linear-storage', action='store_true',
                           help='allow a shared linear texture request to inherit managed buffer storage')
            c.add_argument('--checkpoints', action='store_true',
                           help='include stdout byte offsets and GPU counters in the report (no text)')
            c.add_argument('--profile-blocks', action='store_true',
                           help='sample ARM64 image offsets and count MAP_JIT hits at existing timer checks')
            c.add_argument('--compute-cache-size', type=int, default=0,
                           help='keep up to this many idle compute pipeline handles per process (0 to 256)')
            c.add_argument('--capture-readbacks', type=Path, metavar='NEW_DIR',
                           help='save private synchronized buffer contents up to 4 MiB per file and 128 MiB total')
            c.add_argument('--replay-compute', action='append', default=[], metavar='N_OR_SHA256',
                           help='compare a buffer-only submission on cloned GPU inputs by number or function SHA256')
            c.add_argument('--capture-replay', type=Path, metavar='NEW_DIR',
                           help='save differing replay outputs privately (4 MiB each, 128 MiB total)')
            c.add_argument('--capture-replay-prefixes', type=Path, metavar='NEW_DIR',
                           help='save both differing buffer prefixes locally (256 KiB + 63 bytes each, 128 MiB total)')
            c.add_argument('--replay-records', action='store_true',
                           help='test complete record permutations for bounded GPU replay differences')
            c.add_argument('--replay-mib', type=int, metavar='MiB',
                           help='maximum cloned buffer storage per replay (1 to 1024 MiB, default 512)')
            c.add_argument('--replay-matches', type=int, default=1, metavar='N',
                           help='compare the first N occurrences per function digest per process (1 to 20)')
            c.add_argument('--digest-readbacks', action='store_true',
                           help='hash synchronized managed buffers after each completed command')
            c.add_argument('--digest-transfers', action='store_true',
                           help='also hash individual managed uploads and readbacks for local comparison')
            c.add_argument('--digest-records', action='store_true',
                           help='include transfer digests and hashes of sorted records for buffers up to 4 MiB')
            c.add_argument('--grid-runs', action='store_true',
                           help='include transfer digests and bounded run-length encoded compute grid dimensions')
            c.add_argument('--report', type=Path, help='write a local JSON execution report')
            c.add_argument('--capture-frames', type=Path, metavar='NEW_DIR',
                           help='save selected guest presentations to a new local directory')
            c.add_argument('--capture-at', type=int, action='append', default=[], metavar='PRESENT',
                           help='one-based presentation to capture, repeat up to 32 times')
            c.add_argument('--capture-last', type=int, default=0, metavar='N',
                           help='save the last N presentations at exit, up to 32 without --swapchain')
            c.add_argument('--stop-after-png', nargs=2, action='append', default=[], metavar=('GUEST', 'OUTPUT'),
                           help='stop at the first presentation with all requested guest PNGs closed, copy to '
                                'new files (repeat up to 16 times)')
            c.add_argument('--export-png', nargs=2, action='append', default=[], metavar=('GUEST', 'OUTPUT'),
                           help='copy a guest /tmp/*.png on exit 0 to a new Windows PNG, repeat up to 32 times')
            c.add_argument('--export-data', nargs=2, metavar=('GUEST', 'OUTPUT'),
                           help='copy one closed /tmp file on exit 0 into a new .blend, .kld or .bin of the same type')
            c.add_argument('--frame', type=Path, help='save the last presented frame to a PNG')
    return p


def main(argv=None, *, observer=None, on_progress=None):
    args = list(sys.argv[1:] if argv is None else argv)
    split = args.index('--') if '--' in args else len(args)
    p = parser()
    opts = p.parse_args(args[:split])
    guest = args[split+1:]
    if opts.command != 'run' and guest:
        p.error('only run accepts arguments after --')
    try:
        if opts.command != 'inspect':
            opts.backend = opts.backend.resolve()
            require(opts.backend.suffix.lower() == '.dll', 'expected a Vulkan backend DLL')
        if opts.command == 'doctor':
            from host_tools import probe
            from host_cpu import high_qos, placement
            with placement(opts.prefer_performance_cores, False) as (policy, _), high_qos(opts.high_qos) as qos:
                result = probe(lambda: load_engine(opts.engine), lambda: Metal(opts.backend), CXX, opts.gpu)
                if qos is not None:
                    result['highQoS'] = qos
                if policy is not None:
                    result['cpuPlacement'] = policy
            print(json.dumps(result, indent=2))
            return 0 if result['ready'] else 1
        if opts.command == 'devices':
            devices = list(Metal(opts.backend).adapters())
            require(devices, 'no compatible Vulkan GPU')
            for i, name in devices:
                print(i, name)
            return 0
        program = Program.open(opts.program, opts.entry, discover=opts.command == 'inspect' or opts.cli)
        if opts.cli:
            require(opts.program.is_dir(), '--cli needs an app bundle')
            program.select_cli()
        if opts.command == 'inspect':
            result = dict(candidates=program.candidates(), regularFiles=len(program.files))
            cli = program.cli_entry(result['candidates'])
            if cli:
                result['cliEntry'] = cli
            if (not opts.entry and not opts.cli and opts.program.is_dir()
                    and (not program.entry or program.entry[len(program.bundle+'/Contents/'):]
                         not in result['candidates'])):
                result['entryRequiresSelection'] = True
            else:
                image = program.image(program.entry)
                libs = program.libraries(program.entry, image, opts.library,
                    None if opts.no_libcxx or not CXX.is_file() else CXX, opts.preload_framework, opts.preload_dylib,
                    opts.preload_module)
                result.update(describe(image, libs))
                result['dependencies'] = dependencies(image, libs)
            print(json.dumps(result, indent=2))
            return 0
        opts.inputs = guest_inputs(opts.input) | guest_fonts(opts.font)
        if opts.stdin_file:
            source, = guest_inputs([opts.stdin_file]).values()
            opts.stdin_file = source
            with source.open('rb') as stream:
                opts.stdin_data = stream.read((1 << 20)+1)
            require(len(opts.stdin_data) <= 1 << 20, 'standard input exceeds 1 MiB')
        opts.guest_variables = guest_environment(opts.guest_env)
        key_events(opts.key_tap)
        require(1 <= opts.timeout <= 86400, 'timeout must be 1 to 86400 seconds')
        require(0 <= opts.stop_after_present <= 999999, 'invalid presentation limit')
        if opts.stop_after_present:
            require(not (opts.mtk_frames or opts.export_png), 'presentation limit conflicts with MTKView or PNG export')
            require(all(n <= opts.stop_after_present for n in opts.capture_at), 'capture after presentation limit')
        require(0 <= opts.mtk_frames <= 10000, 'Metal view frame count must be 0 to 10000')
        require(not opts.prefer_main_thread or opts.swapchain, '--prefer-main-thread requires --swapchain')
        require(not opts.swapchain or not (opts.mtk_frames or opts.mtk_window or observer),
                '--swapchain requires the application-driven loop without another presenter')
        require(not opts.mtk_window or opts.mtk_frames, '--mtk-window requires a positive --mtk-frames count')
        if opts.mtk_work_items is not None:
            require(opts.mtk_frames, '--mtk-work-items requires a positive --mtk-frames count')
            require(0 <= opts.mtk_work_items <= 64, 'Metal view work item count must be 0 to 64')
        require(0 <= opts.progress <= 3600, 'progress must be 0 to 3600 seconds')
        require(1 <= opts.metal_heap_mib <= 6144, 'Metal heap budget must be 1 to 6144 MiB')
        require(1 <= opts.buffer_mib <= 6144, 'buffer budget must be 1 to 6144 MiB')
        require(0 <= opts.compute_cache_size <= 256, 'compute cache size must be 0 to 256')
        require(not opts.experimental_unified_metal or opts.experimental_family == 5001,
                'the experimental shared memory device requires --experimental-family 5001')
        require(1 <= opts.map_mib <= 8192, 'mapping budget must be 1 to 8192 MiB')
        require(0 <= opts.reserve_gib <= 256, 'sparse address budget must be 0 to 256 GiB')
        require(1 <= opts.vm_region_mib <= 2048, 'VM region limit must be 1 to 2048 MiB')
        require(0 <= opts.large_mib <= 6144, 'large allocation budget must be 0 to 6144 MiB')
        require(1 <= opts.buffer_handles <= 32768, 'buffer handle limit must be 1 to 32768')
        require(1 <= opts.texture_handles <= 16384, 'texture handle limit must be 1 to 16384')
        require((opts.metal_manifest is None) == (opts.manifest_sha256 is None),
                'supply --metal-manifest and --manifest-sha256 together')
        require(opts.metal_manifest is None or not (opts.msl23 or opts.retry_optimization),
                'a Metal manifest requires the exact language and optimization settings')
        if opts.msl_default:
            require(opts.metal_manifest is not None, '--msl-default requires an exact Metal manifest')
            require(opts.msl_default != '3.1' or opts.guest_macos == '14.0',
                    'MSL 3.1 requires the macOS 14 profile')
        from compute_replay import DEFAULT_MIB, budget, selectors
        opts.replay_compute = selectors(opts.replay_compute, opts.replay_matches)
        require(opts.replay_compute or opts.capture_replay is None, 'replay capture needs --replay-compute')
        if opts.capture_replay_prefixes is not None:
            opts.replay_records = True
        require(opts.replay_compute or not opts.replay_records, 'replay records need --replay-compute')
        require(opts.replay_compute or opts.replay_mib is None, 'replay budget needs --replay-compute')
        if opts.replay_compute:
            if opts.replay_mib is None:
                opts.replay_mib = DEFAULT_MIB
            budget(opts.replay_mib)
            require(opts.report is not None, 'compute replay needs a JSON report')
            opts.digest_transfers = True
        if opts.capture_readbacks is not None:
            opts.digest_transfers = True
            require(opts.report is not None, 'readback capture needs a JSON report')
        require(0 <= opts.capture_last <= 32 and not (opts.capture_last and (opts.capture_at or opts.swapchain)),
                'capture last 1 to 32 presentations without --capture-at or --swapchain')
        require(bool(opts.capture_frames) == bool(opts.capture_at or opts.capture_last),
                'supply --capture-frames with --capture-at or --capture-last')
        require(len(opts.capture_at) == len(set(opts.capture_at)) <= 32 and
                all(1 <= n <= 999999 for n in opts.capture_at), 'invalid presentation selection')
        if opts.stop_after_png:
            require(not (opts.mtk_frames or opts.stop_after_present or opts.export_png),
                    'PNG boundary conflicts with MTKView, presentation limit or PNG export')
            require(len(opts.stop_after_png) <= 16, 'too many guest PNGs')
        if opts.export_png:
            require(not (opts.mtk_frames or opts.stop_after_present), 'PNG export requires normal guest exit')
            require(len(opts.export_png) <= 32, 'too many guest PNGs')
        images = [(src, Path(dst)) for src, dst in (opts.export_png or opts.stop_after_png)]
        outputs = []
        for source, dest in images:
            check_png_path(source)
            require(not dest.exists() and not dest.is_symlink() and
                    not (opts.frame and opts.frame.resolve() == dest.resolve()),
                    'choose a new export PNG separate from the presentation frame')
            outputs.append(dest)
        require(len(set(p.resolve() for p in outputs)) == len(set(s for s, _ in images)) == len(images),
                'duplicate guest PNG or output')
        if opts.export_png:
            opts.export_png = images
        else:
            opts.stop_after_png = images
        exports = [(p, '.png') for p in outputs]
        if opts.export_data:
            require(not (opts.mtk_frames or opts.stop_after_present or opts.stop_after_png),
                    'data export requires normal guest exit')
            src, dst = opts.export_data
            dest = Path(dst)
            check_data_path(src, dest)
            require(not dest.exists() and not dest.is_symlink(), 'choose a new data export file')
            opts.export_data = (src, dest)
            outputs.append(dest)
            exports.append((dest, dest.suffix.lower()))
        if opts.import_save:
            from bundle import _regular
            src = opts.import_save
            require(src.is_file() and _regular(src) and src.stat().st_nlink == 1 and src.suffix.lower() == '.cgsave'
                    and ':' not in src.name and not reserved_name(src.name)
                    and not any(p.suffix.lower() == '.app' for p in src.resolve().parents),
                    'expected a save snapshot outside app bundles')
        if opts.export_save:
            import guest_save
            name, target = opts.export_save
            guest_save.filename(name)
            dest = Path(target)
            require(not (opts.mtk_frames or opts.stop_after_present or opts.stop_after_png),
                    'save export requires application exit or window close')
            require(not dest.exists() and not dest.is_symlink() and ':' not in dest.name and not reserved_name(dest.name),
                    'choose a new save snapshot')
            opts.export_save = (name, dest)
            outputs.append(dest)
            exports.append((dest, '.cgsave'))
        if opts.import_defaults:
            src = opts.import_defaults
            require(src.is_file() and not src.is_symlink() and src.suffix.lower() == '.json'
                    and not any(p.suffix.lower() == '.app' for p in src.resolve().parents),
                    'expected preferences JSON outside app bundles')
        if opts.export_defaults:
            dest = opts.export_defaults
            require(not (opts.mtk_frames or opts.stop_after_present or opts.stop_after_png),
                    'preferences export requires application exit or window close')
            require(not dest.exists() and not dest.is_symlink()
                    and not any(p and dest.resolve() == p.resolve() for p in (opts.report, *outputs)),
                    'choose a separate new preferences file')
            outputs.append(dest)
            exports.append((dest, '.json'))
        captures = []
        for folder in (opts.capture_msl, opts.capture_readbacks, opts.capture_replay,
                       opts.capture_replay_prefixes, opts.capture_frames):
            if folder is None:
                continue
            from capture_directory import checked_directory
            cap = checked_directory(folder)
            require(not any(cap.is_relative_to(p) or p.is_relative_to(cap) for p in captures),
                    'choose separate capture directories')
            require(not any(path and (path.resolve().is_relative_to(cap) or cap.is_relative_to(path.resolve()))
                            for path in (opts.report, opts.frame, *outputs)),
                    'keep reports and frames outside the capture')
            captures.append(cap)
        require(len(guest) <= 255 and sum(len(x.encode())+1 for x in guest) <= 128 << 10,
                'too many argument bytes')
        for output, suffix in [(opts.report, '.json'), (opts.frame, '.png')] + exports:
            if output is None:
                continue
            dest = output.resolve()
            require(dest.suffix.lower() == suffix, 'expected output suffix ' + suffix)
            require(not opts.import_save or dest != opts.import_save.resolve(), 'outputs must be separate from the save')
            require(not opts.import_defaults or dest != opts.import_defaults.resolve(),
                    'outputs must be separate from imported preferences')
            require(dest != opts.stdin_file and dest not in opts.inputs.values() and dest not in program.files.values() and
                    (opts.metal_manifest is None or dest != opts.metal_manifest.resolve()) and not any(
                ancestor.suffix.lower() == '.app' for ancestor in dest.parents),
                'outputs must be separate from guest files and bundles')
            require(not output.is_symlink() and (not dest.exists() or (
                dest.is_file() and dest.stat().st_nlink == 1)), 'output file alias')
            dest.parent.mkdir(parents=True, exist_ok=True)
        return Launcher(program, opts, observer=observer, on_progress=on_progress).execute(guest)
    except Exception as exc:
        print('Congeal | ' + diagnostic(exc), file=sys.stderr)
        return 125
