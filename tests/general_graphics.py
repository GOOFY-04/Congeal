"""Run a stock graphics benchmark through exactly the same launcher as compute apps.

The observer checks the SDK-independent scene and timing evidence. It never
selects a shader variant, maps a file or supplies a workload result.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from gravitymark import (  # noqa: E402
    BENCHMARK_ARGV, EXPECTED, OUT, TIMES, ProgressLog, SceneCapture,
    code_pages, deferred_light_status, hashes,
)
from gravitymark_result import check, needs_pixels, result_lines, scene_work, verified_metrics  # noqa: E402
from runner import BACKEND, host_counters, main as launch, submission_times  # noqa: E402
from import_counts import check_fast_imports  # noqa: E402
from verify_cpu import check_placement, check_profile  # noqa: E402
from bundle import Program  # noqa: E402

SAMPLE_LIMIT = 7
SAMPLE_GAP = 25
REFERENCE = '/tmp/congeal-reference.png'


def image_stats(image):
    """Measure stored RGB code values in the same interior used by SceneCapture."""
    check(image.mode == 'RGBA' and image.size == (1920, 1080), 'wrong frame format')
    middle = image.crop((240, 135, 1680, 945)).convert('RGB')
    histogram = middle.convert('L').histogram()
    return dict(interiorColors=len(middle.getcolors(4096) or ()) or 4097,
                interiorLitPixels=sum(histogram[4:]), nearWhite=sum(histogram[250:]),
                white=histogram[255], lumaSum=sum(i * n for i, n in enumerate(histogram)))


def selected(scenes):
    """Save at most six extra frames, separated by at least 25 seconds."""
    previous = None
    ordinals = []
    for ordinal, item in enumerate(scenes, 1):
        if not item.get('variedInterior'):
            continue
        if previous is None or item['elapsedSeconds'] >= previous + SAMPLE_GAP:
            ordinals.append(ordinal)
            previous = item['elapsedSeconds']
            if len(ordinals) == SAMPLE_LIMIT:
                break
    return ordinals


def capture_selection(numbers, stride):
    check(len(numbers) <= 32 and len(set(numbers)) == len(numbers)
          and all(type(n) is int and 1 <= n <= 999999 and needs_pixels(n, stride) for n in numbers),
          'request up to 32 unique scene numbers on the readback cadence')
    return sorted(numbers)


def capture_times(times, numbers):
    check(not times or not numbers, 'choose scene numbers or elapsed milliseconds')
    check(len(times) <= 32 and all(type(t) is int and 0 <= t <= 999999 for t in times)
          and len(set(times)) == len(times), 'request up to 32 unique elapsed milliseconds')
    return sorted(times)


def due_times(times, index, milestones, item):
    """Advance all elapsed targets reached by this immutable readback."""
    begin = milestones.get('Starting 1920x1080 Metal Benchmark')
    end = item.get('elapsedSeconds')
    check(all(type(t) in (int, float) and 0 <= t < float('inf') for t in (begin, end)),
          'invalid capture timestamps')
    # Scene times have four decimal places, log timestamps have three. Avoid
    # postponing a frame at equality due to binary floating-point rounding.
    ticks = round(end * 10000) - round(begin * 10000)
    while index < len(times) and times[index] * 10 <= ticks:
        index += 1
    return index


def elapsed_selection(times, summary):
    """Replay the time selection without changing the GPU sampling schedule."""
    frames, index = [], 0
    stride = summary.get('sampleEvery', 1)
    for ordinal, item in enumerate(summary['scenePresentations'], 1):
        if not needs_pixels(ordinal, stride):
            continue
        seen = due_times(times, index, summary['milestones'], item)
        if seen != index:
            frames.append(ordinal)
            index = seen
        if index == len(times):
            break
    check(index == len(times), 'requested capture time not reached on a readback')
    return frames


def check_captures(dest, summary, requested, times=()):
    from PIL import Image
    times = capture_times(times, requested)
    if times:
        check(summary.get('captureMs') == times
              and all(type(t) is int for t in summary['captureMs']), 'unexpected capture times')
        requested = elapsed_selection(times, summary)
    else:
        check('captureMs' not in summary, 'unexpected capture times')
    numbers = capture_selection(requested, summary.get('sampleEvery', 1))
    check(numbers == summary.get('capturedScenes', []), 'unexpected capture selection')
    scenes = summary['scenePresentations']
    for n in numbers:
        check(n <= len(scenes), 'requested scene missing')
        with Image.open(dest/'captures'/f'scene-{n}.png') as saved:
            check(saved.format == 'PNG' and saved.mode == 'RGBA' and saved.size == (1920, 1080)
                  and hashlib.sha256(saved.tobytes('raw', 'BGRA')).hexdigest() == scenes[n-1]['bgraSha256'],
                  'changed diagnostic capture')


def inspect_series(dest, summary):
    from PIL import Image
    scenes = summary['scenePresentations']
    first = summary['sceneOrdinal']
    indexes = [first+i-1 for i in selected(scenes[first-1:])]
    check(indexes and indexes[0] == first
          and [row['ordinal'] for row in summary['frameSamples']] == indexes
          and all(s['pixelFormat'] in (80, 81) for s in scenes), 'invalid frame sample sequence')
    for item in summary['frameSamples']:
        n = item['ordinal']
        scene = scenes[n-1]
        name = 'scene.png' if n == first else f'scene-{n}.png'
        with Image.open(dest/name) as saved:
            stats = image_stats(saved)
            check(item == dict(ordinal=n, **stats)
                  and hashlib.sha256(saved.tobytes('raw', 'BGRA')).hexdigest() == scene['bgraSha256']
                  and all(stats[k] == scene[k] for k in ('interiorColors', 'interiorLitPixels')),
                  'changed scene sample')


PHASE_COUNTERS = ('hostThreadNanoseconds', 'guestBlockVisits', 'batchedComputeBindings',
                  'packNanoseconds', 'recordNanoseconds', 'commitNanoseconds', 'waitNanoseconds')


def phase_counts(summary, worker):
    """Separate first-present work from the rest of the measured scene."""
    start, end = summary['startCounters'], summary['finishCounters']
    if 'firstFrameCounters' not in summary and not any(k in start or k in end for k in PHASE_COUNTERS):
        return {}
    first = summary.get('firstFrameCounters', {})
    result = {}
    keys = PHASE_COUNTERS
    if any('reusedBindingChecks' in mark for mark in (start, first, end, worker)):
        keys += ('reusedBindingChecks',)
    if any('batchedRenderBindings' in mark for mark in (start, first, end, worker)):
        keys += ('batchedRenderBindings',)
    if any('batchedRenderStates' in mark for mark in (start, first, end, worker)):
        keys += ('batchedRenderStates',)
    for group in (('batchedIndexedDraws', 'batchedInlineBytesCalls', 'batchedRenderRanges', 'batchedRangeRecords'),
                  ('batchedTextureQueries',)):
        # Older workers have no phase checkpoints for these even if they
        # report process-wide totals. Require all phases once one is present.
        if any(k in mark for k in group for mark in (start, first, end)):
            keys += group
    if any('batchedAttachmentCalls' in mark for mark in (start, first, end, worker)):
        keys += ('batchedAttachmentCalls',)
    if any('drawableReadbackNanoseconds' in mark for mark in (start, first, end, worker)):
        keys += ('drawableReadbackNanoseconds',)
    extra = ('batchedComputeDispatches', 'batchedComputeBarriers')
    if any(k in mark for k in extra for mark in (start, first, end, worker)):
        keys += extra
    if any('compactIndirectRecordsSaved' in mark for mark in (start, first, end, worker)):
        keys += ('compactIndirectRecordsSaved',)
    multi = ('multiDrawIndirectDraws', 'multiDrawIndirectCalls')
    if any(k in mark for k in multi for mark in (start, first, end, worker)):
        keys += multi
    for k in keys:
        a, b, c, d = (mark.get(k) for mark in (start, first, end, worker))
        check(all(type(v) is int for v in (a, b, c, d)) and 0 <= a <= b <= c <= d,
              'invalid submission counter ' + k)
        result[k] = c - a
        result['firstFrame' + k[0].upper() + k[1:]] = b - a
    if 'batchedRangeRecords' in result:
        fields = ('batchedRenderRanges', 'batchedRangeRecords', 'batchedInlineBytesCalls', 'batchedRenderBindings')
        prev = dict.fromkeys(fields, 0)
        for mark in (start, first, end, worker):
            ranges, rows, uploads, bindings = (mark[k] - prev[k] for k in fields)
            check(ranges <= rows <= ranges * 16 and ranges + uploads <= bindings,
                  'invalid render message totals in phase')
            prev = mark
    if 'compactIndirectRecordsSaved' in result:
        before = lost = 0
        for mark in (start, first, end, worker):
            total, packed = mark.get('batchedIndirectDraws'), mark['compactIndirectRecordsSaved']
            check(type(total) is int and packed-lost <= total-before, 'invalid indirect compression totals')
            before, lost = total, packed
    check(0 < result['hostThreadNanoseconds'] and
          result['batchedComputeBindings'] <= worker['nativeObjCCalls'], 'invalid CPU observation')
    return result


def validation_counts(summary, require_native=False, require_parallel=False, require_readback=False,
                      require_overlap=False):
    """Validate observer time separately from translation, readback and GPU timing."""
    from graphics_summary import readback_times, worker_times
    scenes = summary.get('scenePresentations', ())
    samples = sum(s.get('readback', True) for s in scenes)
    work = worker_times(summary, samples, 'pixelStatsSha256' in summary,
                        summary.get('benchmarkSeconds', 0), require_parallel)
    work.update(readback_times(summary, samples, summary.get('benchmarkSeconds', 0),
                               require_readback, require_overlap, presentations=len(scenes)))
    names = ('firstFrameValidationNanoseconds', 'validationNanoseconds')
    if require_native or 'pixelStatsSha256' in summary:
        digest = summary.get('pixelStatsSha256')
        check(isinstance(digest, str) and re.fullmatch('[0-9a-f]{64}', digest),
              'wrong pixel statistics helper digest')
        if require_native:
            from host_tools import helper_path
            path = helper_path(ROOT/'pebble-lab/darwin/pixel_stats.c')
            check(path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest,
                  'pixel statistics helper does not match report')
    elif not any(k in summary for k in names):
        return {}
    a, b = (summary.get(k) for k in names)
    check(type(a) is int and type(b) is int and 0 < a <= b < (summary['benchmarkSeconds']+1)*1e9,
          'invalid validation times')
    work.update(zip(names, (a, b)))
    return work


def analyze_readback(raw, pixel_stats):
    started, cpu = time.perf_counter_ns(), time.thread_time_ns()
    pixels = SceneCapture.analyze(raw, pixel_stats)
    return pixels, time.perf_counter_ns()-started, time.thread_time_ns()-cpu


class PreviewClosed(Exception):
    """The user closed the host window before the benchmark finished."""


def opening_reveal(milestones, scenes):
    """Only the observer's first scene time controls the preview, never the guest clock."""
    begin = milestones.get('Starting 1920x1080 Metal Benchmark')
    first = scenes[0].get('elapsedSeconds') if scenes else None
    check(type(begin) in (float, int) and type(first) in (float, int)
          and 0 <= begin < float('inf') and begin - .001 <= first < float('inf'),
          'invalid opening milestones')
    # Both delayed native and translated runs flashed at about five seconds.
    # This is a display heuristic, independent of color and the readback stride.
    return 5 if round(first - begin, 4) >= 4 else 1


def check_window(summary, required=False, reveal_at=None):
    """Keep a visible run distinct from the offscreen control series."""
    if not required and 'windowFrames' not in summary:
        check('windowRevealAt' not in summary and 'windowAutoReveal' not in summary
              and reveal_at in (None, 1), 'reveal requires a window')
        return
    displayed = summary.get('windowFrames')
    check(type(displayed) is int and displayed == len(summary['scenePresentations']) > 0,
          'incomplete Win32 presentation')
    if 'windowAutoReveal' in summary:
        check(summary['windowAutoReveal'] is True and reveal_at is None, 'conflicting window reveal settings')
        reveal_at = opening_reveal(summary.get('milestones', {}), summary['scenePresentations'])
    elif reveal_at is None:
        # Older summaries without a reveal option always opened at scene 1.
        reveal_at = 1
    reveal = summary.get('windowRevealAt', 1)
    check(type(reveal_at) is int and type(reveal) is int and reveal == reveal_at
          and 1 <= reveal <= min(120, displayed),
          'unexpected first visible scene')
    print('PASS Win32 window', displayed, 'presentations, first visible scene', reveal)


class Evidence:
    def __init__(self, native_pixels=False, parallel=False, *, parallel_readback=False, overlap_present=False,
                 window=False, swapchain=False, sample_every=1, reveal_at=None):
        check(not parallel or native_pixels, 'parallel validation requires native pixel statistics')
        self.native_pixels = native_pixels
        self.parallel_readback = parallel_readback or overlap_present
        self.overlap_present = overlap_present
        check(type(sample_every) is int and 1 <= sample_every <= 128 and (swapchain or sample_every == 1),
              'sparse sampling requires a swapchain and a stride from 1 to 128')
        self.swapchain = swapchain
        self.sample_every = sample_every
        self.window = window or swapchain
        check(reveal_at is None or (type(reveal_at) is int and 1 <= reveal_at <= 120
                                   and (self.window or reveal_at == 1)), 'invalid window reveal')
        self.reveal_at = reveal_at if self.window else 1
        self.preview = None
        self.window_frames = 0
        self.transfer = None
        self.parallel = parallel
        self.executor = self.pending = None
        self.worker_frames = self.worker_cpu_ns = self.wait_ns = 0
        self.observer_ns = 0
        self.log = ProgressLog()
        self.data = {}
        self.times = None
        self.reference = None
        self.measured_presents = None
        self.export_image = False
        self.capture = None
        self.scene = None
        self.samples = {}
        self.capture_at = []
        self.capture_ms = []
        self.capture_index = 0
        self.diagnostics = {}
        self.next_sample = 0

    @staticmethod
    def counters(enc):
        vm, gate = enc.vm, enc.vm.native_gate
        return dict(hostThreadNanoseconds=host_counters(vm)['hostThreadNanoseconds'],
                    guestBlockVisits=vm.extension.threads.block_visits,
                    batchedRenderBindings=gate.render_bindings if gate else 0,
                    batchedRenderStates=gate.render_states if gate else 0,
                    batchedAttachmentCalls=gate.attachment_calls if gate else 0,
                    batchedTextureQueries=gate.texture_calls if gate else 0,
                    batchedIndexedDraws=gate.indexed_draws if gate else 0,
                    batchedInlineBytesCalls=gate.inline_bytes if gate else 0,
                    batchedRenderRanges=gate.range_calls if gate else 0,
                    batchedRangeRecords=gate.range_records if gate else 0,
                    reusedBindingChecks=gate.reused_bindings if gate else 0,
                    batchedComputeBindings=gate.binding_calls if gate else 0,
                    batchedComputeDispatches=gate.dispatch_calls if gate else 0,
                    batchedComputeBarriers=gate.barrier_calls if gate else 0, **submission_times(enc),
                    batchedIndirectDraws=gate.render_calls if gate else 0,
                    submissions=enc.submissions, backendBatches=enc.vulkan_submissions,
                    gpuTimedBatches=enc.gpu_timed_batches, gpuNanoseconds=enc.gpu_nanoseconds,
                    backendSeconds=round(enc.backend_seconds, 6), draws=enc.completed_draws,
                    dispatches=enc.completed_dispatches)

    def started(self, vm):
        check(not self.data, 'unexpected child process')
        pages = [code_pages(image.raw) for image in vm.image.images]
        check(pages == [130, 3140], 'unexpected image or library')
        self.data.update(verifiedArm64CodePages=pages)
        self.log.start = time.monotonic()
        # Preserve stdout itself and collect a private copy of its bytes.
        checkpoint = vm.stdout.on_write

        def observe(data, size):
            if checkpoint:
                checkpoint(data, size)
            if self.parallel_readback and vm.pending_graphics is None:
                vm.encoder.finish_present()
            self.log.extend(data)
            for stage, key in (('Starting 1920x1080 Metal Benchmark', 'startCounters'),
                               ('Benchmark Finished', 'finishCounters')):
                if stage in self.log.times and key not in self.data:
                    if key == 'finishCounters':
                        vm.encoder.finish_present()
                        self.drain()
                        if self.export_image:
                            # The application draws the results overlay after timing
                            # ends. Never count its export pass as a benchmark frame.
                            self.measured_presents = vm.encoder.presented
                            vm.encoder.on_complete = vm.encoder.on_present = vm.encoder.present_gpu = None
                            vm.encoder.overlap_present = False
                            vm.encoder.readback_executor = None
                    self.data[key] = self.counters(vm.encoder)

        vm.stdout.on_write = observe
        vm.stdout.start = self.log.start
        vm.trace_launches = True
        stats = None
        if self.native_pixels:
            from pixel_stats import BgraStats
            stats = BgraStats()
            self.data['pixelStatsSha256'] = stats.sha256
        self.capture = SceneCapture(vm, benchmark=True, verbose=False, pixel_stats=stats)
        vm.encoder.on_complete = self.capture.complete
        vm.encoder.on_present = self.present
        if self.swapchain:
            vm.encoder.present_gpu = self.present_gpu

    def prepare_window(self, vm):
        # GravityMark drives its own CAMetalLayer loop without an MTKView tick.
        if self.preview is None:
            from window import Window
            candidates = [p for p, (kind, obj, _) in vm.objects.items()
                          if isinstance(obj, dict) and obj.get('visible') and 'frame' in obj
                          and vm.objc.inherits(kind, 'NSWindow')]
            check(len(candidates) == 1 and vm.window is None, 'expected one visible guest window')
            visible = self.reveal_at == 1
            self.preview = vm.window = (Window(vm, visible=visible, vulkan=True) if self.swapchain
                                        else Window(vm, visible=visible))
            self.preview.attach(candidates[0])
            # Only local host controls. The benchmark supplies its own camera.
            self.preview.input_enabled = False
        self.preview.poll()
        if self.preview.closed:
            raise PreviewClosed()

    def choose_reveal(self):
        # The first readback is synchronous on both display paths. Vulkan
        # already presented into a hidden window. GDI has not created one yet.
        if self.reveal_at is not None:
            return
        check(len(self.capture.candidates) == 1 and self.window_frames == int(self.swapchain),
              'missing first scene for automatic reveal')
        self.reveal_at = opening_reveal(self.log.times, self.capture.candidates)
        self.data['windowAutoReveal'] = True
        if self.swapchain and self.reveal_at == 1:
            self.preview.show_presented_preview()

    def note_presentation(self):
        self.window_frames += 1
        if self.reveal_at is None:
            check(self.swapchain and self.window_frames == 1 and not self.preview.preview_visible(),
                  'unexpected window state before first readback')
        elif self.reveal_at > 1 and self.window_frames <= self.reveal_at:
            check(not self.preview.preview_visible(), 'preview was shown before the selected scene')
            if self.window_frames == self.reveal_at:
                self.preview.show_presented_preview()
                self.data['windowRevealAt'] = self.window_frames
                print('Congeal | opening preview at scene', self.window_frames, flush=True)

    def present_gpu(self, vm, desc, texture):
        if not self.capture.started:
            return None
        self.prepare_window(vm)
        info = self.preview.present_gpu(vm.handle(desc['device'], 'MTLDevice'), texture)
        self.note_presentation()
        check(info['frame'] == self.window_frames, 'unexpected Vulkan presentation sequence')
        if self.window_frames == 1:
            print('Congeal | Win32 Vulkan swapchain |', info['mode'], info['width'], 'x', info['height'],
                  '| sample every', self.sample_every, flush=True)
        return info, needs_pixels(self.window_frames, self.sample_every)

    def display(self, vm, raw):
        self.prepare_window(vm)
        self.preview.present(raw, 1920, 1080)
        if not self.window_frames:
            if self.reveal_at == 1:
                self.preview.reveal_preview()
            print('Congeal | Win32 window | 1920x1080 Metal scene', flush=True)
        self.note_presentation()

    def present(self, frame, raw):
        cap = self.capture
        if not cap.started:
            return
        check((frame['width'], frame['height']) == (1920, 1080)
              and frame['status'] == 4 and frame['pixelFormat'] in (80, 81), 'invalid scene frame')
        if self.swapchain:
            self.drain()
            ordinal = len(cap.candidates) + 1
            check(frame['swapchain']['frame'] == ordinal and
                  frame['readback'] is needs_pixels(ordinal, self.sample_every), 'wrong swapchain frame')
            if not frame['readback']:
                check(raw is None and 'blitStatus' not in frame, 'unexpected drawable bytes')
                stats = cap.snapshot(frame)
                stats.update(pixelFormat=frame['pixelFormat'], swapchain=frame['swapchain'], readback=False)
                cap.publish(stats, {})
                return
        check(frame['blitStatus'] == 4, 'invalid scene frame')
        # Capture the readback boundary before pumping Win32 messages. A
        # move/resize can block the window thread, even after the GPU is done.
        self.observe_scene(cap, frame, raw)
        if self.window and self.reveal_at is None:
            self.choose_reveal()
        if self.swapchain:
            stats = self.pending[1] if self.pending is not None else cap.candidates[-1]
            stats.update(swapchain=frame['swapchain'], readback=True)
        elif self.window:
            self.display(cap.vm, raw)

    def observe_scene(self, cap, frame, raw):
        if self.parallel and cap.candidates:
            # The first frame establishes the normal synchronous counter boundary.
            # Only one immutable, already-read-back frame may be in flight.
            self.drain()
            check(type(raw) is bytes and len(raw) == 1920*1080*4, 'expected immutable BGRA8 frame')
            if self.executor is None:
                from concurrent.futures import ThreadPoolExecutor
                self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='pixel-check')
            stats = cap.snapshot(frame)
            stats['pixelFormat'] = frame['pixelFormat']
            task = self.executor.submit(analyze_readback, raw, cap.pixel_stats)
            self.pending = (task, stats, raw)
            return
        begin = time.perf_counter_ns()
        cap.present(frame, raw)
        self.observer_ns += time.perf_counter_ns() - begin
        if len(cap.candidates) == 1:
            self.data['firstFrameValidationNanoseconds'] = self.observer_ns
            if 'startCounters' in self.data:
                self.data['firstFrameCounters'] = self.counters(cap.vm.encoder)
            if self.overlap_present:
                cap.vm.encoder.overlap_present = True
            elif self.parallel_readback:
                from concurrent.futures import ThreadPoolExecutor
                self.transfer = ThreadPoolExecutor(max_workers=1, thread_name_prefix='gpu-readback')
                cap.vm.encoder.readback_executor = self.transfer
        cap.candidates[-1]['pixelFormat'] = frame['pixelFormat']
        self.keep(raw)

    def drain(self):
        if self.pending is None:
            return
        task, stats, raw = self.pending
        self.pending = None
        begin = time.perf_counter_ns()
        pixels, elapsed, cpu = task.result()
        self.wait_ns += time.perf_counter_ns() - begin
        self.worker_frames += 1
        self.worker_cpu_ns += cpu
        self.observer_ns += elapsed
        self.capture.publish(stats, pixels)
        self.keep(raw)

    def close(self):
        try:
            self.drain()
        finally:
            if self.transfer is not None:
                self.transfer.shutdown(wait=True)
                self.transfer = None
            if self.executor is not None:
                self.executor.shutdown(wait=True)
                self.executor = None
            # The guest process owns and closes the Win32 window.
            self.preview = None
            self.capture = None

    def keep(self, raw):
        cap = self.capture
        item = cap.candidates[-1]
        if self.capture_index < len(self.capture_ms):
            seen = due_times(self.capture_ms, self.capture_index, self.log.times, item)
            if seen != self.capture_index:
                self.capture_at.append(len(cap.candidates))
                self.capture_index = seen
        if len(cap.candidates) in self.capture_at:
            self.diagnostics[len(cap.candidates)] = bytes(raw)
        if (self.scene is None and item['variedInterior'] and item['indirectDraws']
                and item['dispatches'] and item['mrtDraws'] and item['depthPasses']
                and item['bgraSha256'] != cap.loading_hash):
            self.scene = bytes(raw)
            self.data['sceneOrdinal'] = len(cap.candidates)
        if (self.scene is not None and item['variedInterior'] and len(self.samples) < SAMPLE_LIMIT
                and item['elapsedSeconds'] >= self.next_sample):
            self.samples[len(cap.candidates)] = bytes(raw)
            self.next_sample = item['elapsedSeconds'] + SAMPLE_GAP

    def finished(self, vm, code):
        check(vm.pending_graphics is None, 'unfinished GPU work at guest exit')
        vm.encoder.finish_present()
        self.drain()
        if self.window:
            self.data['windowFrames'] = self.window_frames
        if self.swapchain:
            self.data['sampleEvery'] = self.sample_every
        if self.parallel_readback:
            self.data['readbackWaitNanoseconds'] = vm.encoder.readback_wait_ns
            if self.overlap_present:
                self.data.update(readbackInlineFrames=vm.encoder.readback_frames,
                                 readbackInlineNanoseconds=vm.encoder.readback_copy_ns,
                                 readbackAfterSubmitFrames=vm.encoder.readback_after_submit)
            else:
                self.data.update(readbackWorkerFrames=vm.encoder.readback_frames,
                                 readbackWorkerNanoseconds=vm.encoder.readback_copy_ns)
        if self.overlap_present:
            self.data.update(deferredCommands=vm.encoder.deferred_commands,
                             deferredNanoseconds=vm.encoder.deferred_ns,
                             deferredWaitNanoseconds=vm.encoder.deferred_wait_ns)
        if self.parallel:
            self.data.update(validationWorkerFrames=self.worker_frames,
                             validationWorkerCpuNanoseconds=self.worker_cpu_ns,
                             validationWaitNanoseconds=self.wait_ns)
        enc, cap = vm.encoder, self.capture
        check(vm is cap.vm and self.log == vm.stdout, 'inconsistent observation')
        self.times = vm.extension.files.get(TIMES)
        self.reference = vm.extension.files.get(REFERENCE)
        if self.measured_presents is not None:
            self.data['exportPresents'] = vm.encoder.presented - self.measured_presents
        self.data.update(
            validationNanoseconds=self.observer_ns,
            exitCode=code, status='incomplete', elapsedSeconds=round(time.monotonic()-self.log.start, 3),
            startupVerified=bool(vm.entered_main and vm.initialized == len(vm.image.initializers)
                                 and enc.presented and enc.completed_draws and self.scene
                                 and any('Metal 1,000,000' in t for t in vm.kit.window_titles)
                                 and all(s in self.log for s in (b'Creating 1920x1080 Metal Window',
                                                               b'313 files', b'Creating SceneManager'))),
            creatingAsteroids=b'Creating 1,000,000 Asteroids' in self.log,
            updatingScene=b'Updating Scene' in self.log, milestones=self.log.times,
            deferredLight=deferred_light_status(vm.compilations),
            pipelineFailures=len(vm.pipeline_failures), presented=self.measured_presents or enc.presented,
            scenePresentations=cap.candidates, lastLoadingBgraSha256=cap.loading_hash,
        )
        # Do not retain the emulated process after the launcher closes it.
        self.capture = None


def shader_args(opts):
    manifest = getattr(opts, 'metal_manifest', None)
    digest = getattr(opts, 'manifest_sha256', None)
    check(bool(manifest) == bool(digest), 'provide a Metal manifest and SHA-256 together')
    capture = getattr(opts, 'capture_msl', None)
    check(not (manifest and capture), 'capture and manifest replay must be separate runs')
    if capture:
        return ['--msl23', '--capture-msl', str(capture.resolve())]
    if manifest:
        return ['--metal-manifest', str(manifest.resolve()), '--manifest-sha256', digest.lower()]
    return ['--msl23']


def check_shaders(opts, execution, worker):
    """Reject a silent downgrade or accidental cache hit in a strict run."""
    flags = shader_args(opts)
    capture = getattr(opts, 'capture_msl', None)
    check(('metalCapture' in execution) == bool(capture), 'unexpected shader capture setting')
    if capture:
        from metal_requests import read_requests
        from collections import Counter
        meta = execution['metalCapture']
        requests, pairs = read_requests(capture/'requests.json', meta['sha256'], include_links=True)
        sources = {k[0]: src for k, (_, src) in requests.items()}
        modes = Counter((item['version'], item['fastMath'], len(item['definitions']))
                        for item, _ in requests.values())
        check(meta['sources'] == len(sources) == worker['distinctSources'] == 244
              and meta['requests'] == len(requests) == 244 and meta['bytes'] == sum(map(len, sources.values()))
              and modes == {('1.2', True, 0): 4, ('3.0', True, 0): 240}
              and len(pairs) == 44, 'unexpected source requests or render pairs')
    if flags[0] == '--msl23':
        check('metalManifestSha256' not in execution and not worker.get('manifestHits')
              and worker['versionFallbacks'] == worker['mslVersions'].get('2.3', 0) > 0,
              'expected explicit MSL 2.3 compatibility mode')
        return
    # The application issues 22 additional MSL 3.0 requests while exporting its final frame.
    msl30 = 312 if getattr(opts, 'reference', False) else 290
    check(execution.get('metalManifestSha256') == flags[-1] and not worker['versionFallbacks']
          and worker['manifestHits'] == worker['acceptedLibraries'] == worker['mslRequests']
          and worker['manifestMisses'] == worker['diskCacheHits'] == 0
          and worker['mslVersions'] == {'1.2': 4, '3.0': msl30}
          and sum(worker['mslVersions'].values()) == worker['mslRequests'],
          'wrong Metal language or manifest coverage')
    from metal_manifest import load
    cache = load(opts.metal_manifest, flags[-1])
    check(len(cache) == worker['distinctSources'] == 244, 'unexpected manifest size')


def command(opts, report):
    engine = getattr(opts, 'engine', None)
    return ['run', '--entry', 'MacOS/GravityMark', '--no-libcxx', '--gpu', opts.gpu,
            *shader_args(opts), '--buffer-mib', '5120', '--texture-handles', '16384', '--quiet',
            '--timeout', str(opts.timeout), '--progress', str(opts.progress),
            *(['--native-imports'] if opts.native_imports else []),
            *(['--engine', str(engine.resolve())] if engine else []),
            *(['--high-qos'] if getattr(opts, 'high_qos', False) else []),
            *(['--prefer-performance-cores'] if opts.prefer_performance_cores else []),
            *(['--profile-blocks'] if opts.profile_blocks else []),
            *(['--backend', str(opts.backend.resolve())] if opts.backend else []),
            '--report', str(report), str(opts.app), '--', *BENCHMARK_ARGV[1:],
            *(['-image', REFERENCE] if getattr(opts, 'reference', False) else [])]


def total_presents(summary):
    extra = summary.get('exportPresents', 0)
    check(type(extra) is int and extra >= 0, 'invalid post-benchmark presentation count')
    return summary['presented'] + extra


def verify_saved(opts):
    """Recheck file identities, frame timing, workload shape and the captured scene."""
    dest = opts.save
    summary = json.loads((dest/'summary.json').read_bytes())
    check(('exportPresents' in summary) == ('referenceSha256' in summary) == getattr(opts, 'reference', False),
          'inconsistent export evidence')
    if 'referenceSha256' in summary:
        check(summary['exportPresents'] == 1, 'expected one extra presentation for image export')
        check(hashlib.sha256((dest/'reference.png').read_bytes()).hexdigest() == summary['referenceSha256'],
              'changed application image')
    execution = json.loads((dest/'execution.json').read_bytes())
    check(summary['status'] == 'benchmark-finished' and execution['status'] == 'guest-exited'
          and execution['exitCode'] == 0 and execution['backend'] == 'Vulkan'
          and execution['guestNetwork'] is False, 'unexpected launcher status')
    check(summary['executionSha256'] == hashlib.sha256((dest/'execution.json').read_bytes()).hexdigest(),
          'changed execution report')
    check(hashes(opts.app/'Contents') == summary['inputSha256'] == EXPECTED, 'unexpected input files')
    program = Program.open(opts.app, 'MacOS/GravityMark')
    image = program.image(program.entry)
    libraries = program.libraries(program.entry, image, (), None)
    check([code_pages(obj.raw) for obj in [image, *(lib.image for lib in libraries)]]
          == summary['verifiedArm64CodePages'] == [130, 3140], 'unexpected ARM64 pages')
    worker, = execution['processes']
    if opts.gpu and not opts.gpu.isdecimal():
        check(opts.gpu.casefold() in worker['device'].casefold(), 'unexpected Vulkan device')
    check_placement(execution)
    check(('highQoS' in execution) == getattr(opts, 'high_qos', False), 'CPU QoS preference mismatch')
    if opts.profile_blocks:
        check_profile(worker, [image, *(lib.image for lib in libraries)])
    check(execution.get('cpuPlacement', {}).get('requested', False) is opts.prefer_performance_cores
          and ('blockProfile' in worker) == opts.profile_blocks, 'CPU profile or preference mismatch')
    check(worker['arm64Sha256'] == hashlib.sha256(image.raw).hexdigest()
          and worker['linkedSha256'] == [EXPECTED['MacOS/libTellusim_arm64.dylib']]
          and worker['presents'] == total_presents(summary) and worker['exitCode'] == 0
          and worker['nativeImports'] is opts.native_imports and worker['enteredMain']
          and worker['acceptedLibraries'] == worker['mslRequests'] > 0
          and worker['pipelineFailures'] == 0 and worker['computePipelines'] and worker['textureViews'],
          'wrong Metal bridge or ARM64 program')
    check_shaders(opts, execution, worker)
    check_fast_imports(worker)
    if getattr(opts, 'engine', None):
        check(execution.get('engineSha256') == hashlib.sha256((opts.engine/'unicorn.dll').read_bytes()).hexdigest(),
              'engine directory does not match report')
    for key, path in (('backendSha256', opts.backend or BACKEND),
                      ('engineSha256', opts.engine_dll), ('nativeImportsSha256', opts.native_bridge)):
        if path is not None:
            check(execution.get(key) == hashlib.sha256(path.read_bytes()).hexdigest(), 'changed ' + key)
    description = (dest/'messages.txt').read_bytes().decode('ascii')
    times = (dest/'times.txt').read_bytes()
    check(result_lines(description) == description and hashlib.sha256(times).hexdigest() == summary['timesSha256'],
          'changed timing or result messages')
    metrics = verified_metrics(summary, description, times)
    check(all(summary[k] == v for k, v in metrics.items()), 'changed benchmark result')
    start, finish = summary['startCounters'], summary['finishCounters']
    keys = ('submissions', 'backendBatches', 'gpuTimedBatches', 'gpuNanoseconds', 'backendSeconds',
            'draws', 'dispatches')
    check(all(0 <= start[k] <= finish[k] <= worker[k] for k in keys), 'invalid benchmark counters')
    prev = dict.fromkeys(keys, 0)
    for mark in (start, finish, worker):
        timed = mark['gpuTimedBatches'] - prev['gpuTimedBatches']
        check(timed <= mark['backendBatches'] - prev['backendBatches']
              and (timed or mark['gpuNanoseconds'] == prev['gpuNanoseconds']),
              'inconsistent benchmark timestamps')
        prev = mark
    work = scene_work(summary)
    work.update(phase_counts(summary, worker))
    check(work.get('batchedComputeBarriers', 0) <= work['computeBarriers']
          and work.get('batchedComputeDispatches', 0) <= work['dispatches'], 'inconsistent compute batches')
    work.update(validation_counts(summary, getattr(opts, 'native_pixel_stats', False),
                                  getattr(opts, 'parallel_validation', False),
                                  getattr(opts, 'parallel_readback', False),
                                  getattr(opts, 'overlap_present', False)))
    if any('batchedIndirectDraws' in mark for mark in (start, finish, worker)):
        start_n, end_n, total = [mark.get('batchedIndirectDraws') for mark in (start, finish, worker)]
        check(all(type(n) is int for n in (start_n, end_n, total))
              and 0 <= start_n <= end_n <= total <= worker['draws']
              and total + worker.get('nativeNilArcCalls', 0) <= worker['nativeObjCCalls']
              and start_n <= start['draws'] and end_n-start_n <= work['indirectDraws']
              and total-end_n <= worker['draws']-finish['draws']
              and (worker['nativeImports'] or not total), 'inconsistent indirect draw batches')
        work['batchedIndirectDraws'] = end_n-start_n
    scenes = summary['scenePresentations']
    check_window(summary, getattr(opts, 'window', False), getattr(opts, 'reveal_at', None))
    if getattr(opts, 'swapchain', False):
        check(summary.get('sampleEvery') == opts.sample_every, 'unexpected swapchain sampling')
    if 'sampleEvery' in summary:
        print('PASS Vulkan swapchain', len(scenes), 'presents,',
              sum(s['readback'] for s in scenes), 'readbacks, stride', summary['sampleEvery'])
    chosen = scenes[summary['sceneOrdinal']-1]
    check(chosen['maxColors'] >= 4 and chosen['variedInterior'] and chosen['computeBarriers']
          and chosen['mrtDraws'] and chosen['dispatches'] and chosen['depthPasses'] and chosen['indirectDraws']
          and chosen['bgraSha256'] != summary['lastLoadingBgraSha256'], 'missing qualifying scene')
    from PIL import Image
    if 'frameSamples' in summary or any('pixelFormat' in s for s in scenes):
        inspect_series(dest, summary)
    else:
        with Image.open(dest/'scene.png') as saved:
            stats = image_stats(saved)
            check(hashlib.sha256(saved.tobytes('raw', 'BGRA')).hexdigest() == chosen['bgraSha256']
                  and all(stats[k] == chosen[k] for k in ('interiorColors', 'interiorLitPixels')),
                  'saved scene changed')
    check(chosen['interiorColors'] >= 64 and chosen['interiorLitPixels'] >= 11664, 'wrong interior statistics')
    check_captures(dest, summary, getattr(opts, 'capture_at', []), getattr(opts, 'capture_ms', []))
    if opts.check_published:
        from graphics_summary import summarize, verify_public
        doc = json.loads((ROOT/'docs/GravityMark-Runs.json').read_bytes())
        verify_public(doc, (ROOT/'docs/Launcher.md').read_text(encoding='utf-8'))
        row = next((r for r in doc['runs'] if r['executionSha256'] == summary['executionSha256']), None)
        check(row and doc['device'] == worker['device'] and
              row == summarize(summary, execution, work, description, row['runtimeRevision'],
                               times=times if 'pacing' in row else None),
              'no matching published result')
    print('PASS', worker['device'], 'Metal', metrics['score'], 'points,', metrics['fps'], 'FPS,',
          metrics['benchmarkSeconds'], 'seconds,', len(scenes), 'scene frames,', work['distinctFrames'],
          'distinct readbacks')
    return summary, execution, work, description


def save_timing(dest, data, stdout, times):
    """Keep both clocks for diagnosis if timing checks reject a complete run."""
    (dest/'messages.txt').write_bytes(result_lines(stdout).encode('ascii'))
    if times:
        (dest/'times.txt').write_bytes(times)
    try:
        return verified_metrics(data, stdout, times)
    except ValueError:
        elapsed = [s['elapsedSeconds'] for s in data['scenePresentations']]
        (dest/'unverified-elapsed.json').write_text(json.dumps(elapsed)+'\n', encoding='utf-8')
        raise


def run(opts):
    contents = opts.app/'Contents'
    check(hashes(contents) == EXPECTED, 'unexpected application files')
    dest = opts.save.resolve()
    check(not dest.exists() and not any(p.suffix.lower() == '.app' for p in [dest, *dest.parents]),
          'choose a new output directory outside application bundles')
    dest.mkdir(parents=True)
    observer = Evidence(getattr(opts, 'native_pixel_stats', False), getattr(opts, 'parallel_validation', False),
                        parallel_readback=getattr(opts, 'parallel_readback', False),
                        overlap_present=getattr(opts, 'overlap_present', False),
                        window=getattr(opts, 'window', False), swapchain=getattr(opts, 'swapchain', False),
                        sample_every=getattr(opts, 'sample_every', 1), reveal_at=getattr(opts, 'reveal_at', None))
    observer.export_image = getattr(opts, 'reference', False)
    observer.capture_at = capture_selection(getattr(opts, 'capture_at', []), observer.sample_every)
    observer.capture_ms = capture_times(getattr(opts, 'capture_ms', []), observer.capture_at)
    with tempfile.TemporaryDirectory() as temp:
        report = Path(temp)/'run.json'
        try:
            status = launch(command(opts, report), observer=observer)
        finally:
            observer.close()
        check(report.is_file(), 'launcher did not produce an execution report')
        execution = json.loads(report.read_bytes())
    (dest/'execution.json').write_text(json.dumps(execution, indent=2)+'\n', encoding='utf-8')
    if getattr(opts, 'reference', False) and observer.reference:
        (dest/'reference.png').write_bytes(observer.reference)
    if observer.window and execution.get('stop', {}).get('kind') == 'PreviewClosed':
        raise ValueError('Window closed before completion. No benchmark score recorded.')
    if opts.backend:
        check(execution['backendSha256'] == hashlib.sha256(opts.backend.read_bytes()).hexdigest(),
              'unexpected Vulkan backend digest')
    check(status == 0 and execution['status'] == 'guest-exited' and execution['exitCode'] == 0
          and execution['backend'] == 'Vulkan' and execution['guestNetwork'] is False,
          'launcher did not complete normally')
    worker, = execution['processes']
    check(worker['nativeImports'] is opts.native_imports and worker['architecture'] == 'arm64'
          and worker['linkedSha256'] == [EXPECTED['MacOS/libTellusim_arm64.dylib']]
          and worker['device'] and worker['enteredMain'] and worker['draws'] and worker['dispatches']
          and worker['computePipelines'] and worker['presents'] == total_presents(observer.data)
          and worker['acceptedLibraries'] == worker['mslRequests'] > 0
          and not worker['pipelineFailures'], 'wrong guest or pipeline')
    check_shaders(opts, execution, worker)
    data = observer.data
    data.update(inputUnchanged=hashes(contents) == EXPECTED)
    metrics = save_timing(dest, data, observer.log.decode(errors='replace'), observer.times)
    check(observer.scene is not None, 'missing scene')
    chosen = data['scenePresentations'][data['sceneOrdinal']-1]
    check(hashlib.sha256(observer.scene).hexdigest() == chosen['bgraSha256'], 'scene digest mismatch')
    from PIL import Image
    if getattr(opts, 'reference', False):
        check(observer.reference, 'missing application image')
        with Image.open(dest/'reference.png') as ref:
            check(ref.format == 'PNG' and ref.size == (1920, 1080), 'unexpected application image')
            ref.verify()
        data['referenceSha256'] = hashlib.sha256(observer.reference).hexdigest()
    if observer.capture_ms:
        data['captureMs'] = observer.capture_ms
        check(observer.capture_at == elapsed_selection(observer.capture_ms, data),
              'inconsistent timed capture selection')
    if observer.capture_at:
        # Hold only the selected immutable frames. PNG compression must be
        # outside the benchmark interval and independent of its regular samples.
        check(list(observer.diagnostics) == observer.capture_at, 'requested scene missing')
        (dest/'captures').mkdir()
        data['capturedScenes'] = observer.capture_at
        for n, raw in observer.diagnostics.items():
            frame = Image.frombytes('RGBA', (1920, 1080), raw, 'raw', 'BGRA')
            frame.save(dest/'captures'/f'scene-{n}.png')
    data['frameSamples'] = []
    for ordinal, raw in observer.samples.items():
        frame = Image.frombytes('RGBA', (1920, 1080), raw, 'raw', 'BGRA')
        name = 'scene.png' if ordinal == data['sceneOrdinal'] else f'scene-{ordinal}.png'
        frame.save(dest/name)
        data['frameSamples'].append(dict(ordinal=ordinal, **image_stats(frame)))
    data.update(status='benchmark-finished', inputSha256=EXPECTED,
                executionSha256=hashlib.sha256((dest/'execution.json').read_bytes()).hexdigest(),
                timesSha256=hashlib.sha256(observer.times).hexdigest(), **metrics)
    (dest/'summary.json').write_text(json.dumps(data, indent=2)+'\n', encoding='utf-8')
    verify_saved(opts)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, default=OUT/'GravityMark Installer/GravityMark_1.89.app')
    parser.add_argument('--save', type=Path, required=True)
    parser.add_argument('--gpu', default='4060')
    parser.add_argument('--reference', action='store_true', help='save the original benchmark image from -image')
    parser.add_argument('--window', action='store_true', help='show each benchmark scene in a Win32 window')
    parser.add_argument('--swapchain', action='store_true', help='present on the Metal device with Vulkan WSI')
    parser.add_argument('--sample-every', type=int, default=1, help='read back the first two scenes and every Nth interval')
    parser.add_argument('--reveal-at', type=int,
                        help='override first visible scene (auto: 5 after a slow start, 1 otherwise)')
    parser.add_argument('--capture-at', type=int, action='append', default=[],
                        help='save an additional read-back scene by 1-based index, repeat up to 32 times')
    parser.add_argument('--capture-ms', type=int, action='append', default=[],
                        help='capture first available readback at or after elapsed ms, repeat up to 32 times')
    parser.add_argument('--capture-msl', type=Path, help='collect original shader requests in a new private directory')
    parser.add_argument('--metal-manifest', type=Path, help='use exact guest MSL versions via trusted libraries')
    parser.add_argument('--manifest-sha256')
    parser.add_argument('--backend', type=Path, help='trusted Congeal Vulkan DLL')
    parser.add_argument('--verify-only', action='store_true', help='check a saved run without starting a guest')
    parser.add_argument('--check-published', action='store_true', help='also match the published aggregate for this run')
    parser.add_argument('--engine', type=Path, help='select and verify an alternate trusted CPU engine directory')
    parser.add_argument('--engine-dll', type=Path, help='verify the CPU engine digest after execution')
    parser.add_argument('--native-bridge', type=Path, help='verify the import helper digest after execution')
    parser.add_argument('--native-imports', action='store_true')
    parser.add_argument('--native-pixel-stats', action='store_true', help='use the C pixel observer')
    parser.add_argument('--parallel-validation', action='store_true',
                        help='check one completed readback concurrently with guest execution')
    parser.add_argument('--parallel-readback', action='store_true',
                        help='overlap one host drawable readback with guest encoding')
    parser.add_argument('--overlap-present', action='store_true',
                        help='prepare the next guest encoder while one scheduled draw completes')
    parser.add_argument('--high-qos', action='store_true', help='request Windows HighQoS during emulation')
    parser.add_argument('--prefer-performance-cores', action='store_true')
    parser.add_argument('--profile-blocks', action='store_true')
    parser.add_argument('--timeout', type=int, default=3600)
    parser.add_argument('--progress', type=int, default=60)
    try:
        opts = parser.parse_args()
        opts.window |= opts.swapchain
        if opts.reveal_at is not None and (not 1 <= opts.reveal_at <= 120
                                           or (opts.reveal_at != 1 and not opts.window)):
            parser.error('--reveal-at requires a window and a scene between 1 and 120')
        if not 1 <= opts.sample_every <= 128 or (not opts.swapchain and opts.sample_every != 1):
            parser.error('--sample-every requires --swapchain and a stride of 1 to 128')
        capture_selection(opts.capture_at, opts.sample_every)
        capture_times(opts.capture_ms, opts.capture_at)
        shader_args(opts)
        if opts.parallel_validation and not opts.native_pixel_stats:
            parser.error('--parallel-validation requires --native-pixel-stats')
        if opts.check_published and not opts.verify_only:
            parser.error('--check-published requires --verify-only')
        if opts.check_published and (opts.window or opts.capture_at or opts.capture_ms):
            parser.error('--check-published only accepts offscreen runs without extra captures')
        (verify_saved if opts.verify_only else run)(opts)
    except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        print('FAIL', str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
