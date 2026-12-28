"""Check that benchmark scene capture rejects misleading startup evidence."""

import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from gravitymark import BENCHMARK_ARGV, FrameCaptured, ProgressLog, SceneCapture, failed_record
from runtime import HEAP
from general_graphics import Evidence, check_shaders, command, image_stats, inspect_series, selected
from metal_abi import Record
from runner import parser


def state(*records):
    return dict(records=records)


def scene():
    return state(Record(op=2), Record(op=19), Record(op=21), Record(op=4),
                 Record(op=47, slot=1, a=2), Record(op=3, a=1, b=3),
                 Record(op=46), Record(op=4))


class SceneEvidence(unittest.TestCase):
    def test_readback_worker_and_scheduled_commands_require_complete_evidence(self):
        from general_graphics import validation_counts
        base = dict(firstFrameValidationNanoseconds=7, validationNanoseconds=14,
                    readbackWorkerFrames=2, readbackWorkerNanoseconds=220, readbackWaitNanoseconds=5,
                    deferredCommands=1, deferredNanoseconds=120, deferredWaitNanoseconds=9)
        valid = dict(base, benchmarkSeconds=1.0, scenePresentations=[{}, {}, {}])
        self.assertEqual(validation_counts(valid, require_overlap=True), base)
        for k in base:
            if k.startswith(('readback', 'deferred')):
                for bad in (None, -1, True, 2_000_000_000):
                    with self.assertRaisesRegex(ValueError, 'parallel readback|scheduled presentation'):
                        validation_counts(dict(valid, **{k: bad}), require_overlap=True)
                with self.assertRaisesRegex(ValueError, 'parallel readback|scheduled presentation'):
                    validation_counts({a: v for a, v in valid.items() if a != k}, require_overlap=True)
        with self.assertRaisesRegex(ValueError, 'parallel readback'):
            validation_counts(dict(valid, readbackWorkerFrames=1))
        with self.assertRaisesRegex(ValueError, 'scheduled presentation'):
            validation_counts(dict(valid, deferredCommands=3))

    def test_inline_readback_counters_require_a_single_copy_path(self):
        from general_graphics import validation_counts
        base = dict(firstFrameValidationNanoseconds=7, validationNanoseconds=14,
                    readbackInlineFrames=3, readbackInlineNanoseconds=220, readbackWaitNanoseconds=240,
                    readbackAfterSubmitFrames=2, deferredCommands=3, deferredNanoseconds=120,
                    deferredWaitNanoseconds=9)
        valid = dict(base, benchmarkSeconds=1.0, scenePresentations=[{}] * 4)
        self.assertEqual(validation_counts(valid, require_overlap=True), base)
        for wrong in (dict(readbackWorkerFrames=3), dict(readbackWorkerNanoseconds=220),
                      dict(readbackInlineFrames=4), dict(readbackInlineNanoseconds=250),
                      dict(readbackAfterSubmitFrames=4), dict(readbackAfterSubmitFrames=True),
                      dict(readbackAfterSubmitFrames=-1)):
            with self.assertRaisesRegex(ValueError, 'readback'):
                validation_counts(dict(valid, **wrong), require_overlap=True)
        for key in base:
            if key.startswith('readback'):
                with self.assertRaisesRegex(ValueError, 'readback'):
                    validation_counts({k: v for k, v in valid.items() if k != key})

    def test_worker_counts(self):
        from general_graphics import validation_counts
        data = dict(firstFrameValidationNanoseconds=7, validationNanoseconds=14,
                    validationWorkerFrames=2, validationWorkerCpuNanoseconds=0, validationWaitNanoseconds=3)
        valid = dict(data, benchmarkSeconds=1.0, scenePresentations=[{}, {}, {}], pixelStatsSha256='7'*64)
        self.assertEqual(validation_counts(valid, require_parallel=True), data)
        for change in (dict(validationWorkerFrames=True), dict(validationWorkerFrames=1),
                       dict(validationWorkerCpuNanoseconds=-1), dict(validationWorkerCpuNanoseconds=0.1),
                       dict(validationWaitNanoseconds=2_000_000_000)):
            with self.assertRaisesRegex(ValueError, 'parallel validation'):
                validation_counts(dict(valid, **change))
        for key in ('pixelStatsSha256', 'validationWorkerFrames', 'validationWaitNanoseconds',
                    'validationWorkerCpuNanoseconds'):
            with self.assertRaisesRegex(ValueError, 'parallel validation'):
                validation_counts({k: v for k, v in valid.items() if k != key})
        with self.assertRaisesRegex(ValueError, 'parallel validation'):
            validation_counts({}, require_parallel=True)
        with self.assertRaisesRegex(ValueError, 'parallel validation'):
            Evidence(parallel=True)

    def test_validation_counts(self):
        from general_graphics import validation_counts
        counts = dict(firstFrameValidationNanoseconds=7, validationNanoseconds=14)
        valid = dict(counts, benchmarkSeconds=1.0)
        self.assertEqual(validation_counts({}), {})
        self.assertEqual(validation_counts(valid), counts)
        self.assertEqual(validation_counts(dict(valid, pixelStatsSha256='7'*64)), counts)
        for change in (dict(firstFrameValidationNanoseconds=True), dict(validationNanoseconds=0),
                       dict(validationNanoseconds=1.5), dict(firstFrameValidationNanoseconds=15),
                       dict(validationNanoseconds=2_000_000_000), dict(pixelStatsSha256='0'*63),
                       dict(pixelStatsSha256='g'*64), dict(pixelStatsSha256=None)):
            with self.assertRaises(ValueError):
                validation_counts(dict(valid, **change))
        with self.assertRaises(ValueError):
            validation_counts(valid, require_native=True)

    def test_phase_counts_bind_first_frame_to_execution(self):
        from general_graphics import PHASE_COUNTERS, phase_counts
        worker = dict.fromkeys(PHASE_COUNTERS, 20)
        worker['nativeObjCCalls'] = 30
        report = dict(startCounters=dict.fromkeys(PHASE_COUNTERS, 2),
                      firstFrameCounters=dict.fromkeys(PHASE_COUNTERS, 5),
                      finishCounters=dict.fromkeys(PHASE_COUNTERS, 12))
        marks = phase_counts(report, worker)
        self.assertEqual(marks['firstFrameHostThreadNanoseconds'], 3)
        self.assertEqual(marks['waitNanoseconds'], 10)
        self.assertEqual(phase_counts(dict(startCounters={}, finishCounters={}), worker), {})
        for key in PHASE_COUNTERS:
            for value in (-1, 1, 13, True, 3.5, None):
                changed = dict(report, firstFrameCounters=dict(report['firstFrameCounters'], **{key: value}))
                with self.assertRaises(ValueError):
                    phase_counts(changed, worker)
            with self.assertRaises(ValueError):
                phase_counts(report, dict(worker, **{key: 11}))

    def test_render_phase_separates_messages_from_rows(self):
        from general_graphics import PHASE_COUNTERS, phase_counts
        worker = dict.fromkeys(PHASE_COUNTERS, 20)
        worker['nativeObjCCalls'] = 100
        report = dict(startCounters=dict.fromkeys(PHASE_COUNTERS, 2),
                      firstFrameCounters=dict.fromkeys(PHASE_COUNTERS, 5),
                      finishCounters=dict.fromkeys(PHASE_COUNTERS, 12))
        for n, mark in enumerate((*report.values(), worker)):
            mark.update(batchedRenderBindings=2*n, batchedRenderRanges=n, batchedRangeRecords=16*n,
                        batchedInlineBytesCalls=n, batchedIndexedDraws=n, batchedTextureQueries=7*n)
        result = phase_counts(report, worker)
        self.assertEqual(result['batchedRangeRecords'], 32)
        self.assertEqual(result['firstFrameBatchedTextureQueries'], 7)
        for change in (dict(batchedRangeRecords=49), dict(batchedRenderBindings=5), dict(batchedTextureQueries=13)):
            with self.assertRaises(ValueError):
                phase_counts(report, dict(worker, **change))
        del report['firstFrameCounters']['batchedRenderRanges']
        with self.assertRaises(ValueError):
            phase_counts(report, worker)

    def test_compact_draw_count_is_bounded_by_each_native_batch(self):
        from general_graphics import PHASE_COUNTERS, phase_counts
        worker = dict.fromkeys(PHASE_COUNTERS, 20)
        worker['nativeObjCCalls'] = 30
        report = dict(startCounters=dict.fromkeys(PHASE_COUNTERS, 2),
                      firstFrameCounters=dict.fromkeys(PHASE_COUNTERS, 5),
                      finishCounters=dict.fromkeys(PHASE_COUNTERS, 12))
        for mark, total, packed in zip((*report.values(), worker), (5, 14, 45, 50), (0, 9, 39, 41)):
            mark.update(batchedIndirectDraws=total, compactIndirectRecordsSaved=packed)
        result = phase_counts(report, worker)
        self.assertEqual(result['compactIndirectRecordsSaved'], 39)
        self.assertEqual(result['firstFrameCompactIndirectRecordsSaved'], 9)
        for key in ('batchedIndirectDraws', 'compactIndirectRecordsSaved'):
            with self.assertRaises(ValueError):
                phase_counts(report, dict(worker, **{key: True}))
        with self.assertRaises(ValueError):
            phase_counts(report, dict(worker, compactIndirectRecordsSaved=46))

    def test_launcher_can_select_cpu_engine_after_import(self):
        import subprocess
        import sys
        tests = Path(__file__).resolve().parent
        code = ("import sys;sys.path.insert(0,sys.argv[1]);import general_graphics;"
                "assert 'unicorn' not in sys.modules")
        subprocess.run([sys.executable, '-I', '-B', '-c', code, str(tests)], check=True)

    @classmethod
    def setUpClass(cls):
        row = b''.join(bytes((x % 256, x % 71, 120, 255)) for x in range(1920))
        cls.varied = row * 1080

    def setUp(self):
        self.vm = SimpleNamespace(stdout=bytearray(), encoder=SimpleNamespace(
            frame=b'previous frame', presented=317))
        self.tracker = SceneCapture(self.vm)
        self.frame = dict(width=1920, height=1080, status=4, blitStatus=4, presented=318, pixelFormat=80)

    def start(self):
        self.vm.stdout.extend(b'Starting 1920x1080 Metal Benchmark\n')

    def test_general_launcher_uses_original_benchmark_arguments(self):
        for native in (False, True):
            opts = SimpleNamespace(app=Path('Demo.app'), gpu='4060', native_imports=native,
                                   backend=Path('runtime.dll') if native else None, timeout=3000, progress=30,
                                   prefer_performance_cores=native, profile_blocks=native, high_qos=native)
            cmd = command(opts, Path('run.json'))
            args = parser().parse_args(cmd[:cmd.index('--')])
            if opts.backend:
                self.assertEqual(args.backend, opts.backend.resolve())
            else:
                self.assertNotIn('--backend', cmd)
            self.assertEqual(cmd[cmd.index('--') + 1:], BENCHMARK_ARGV[1:])
            opts.reference = True
            self.assertEqual(command(opts, Path('run.json')), cmd + ['-image', '/tmp/congeal-reference.png'])
            self.assertEqual((args.command, args.program, args.entry),
                             ('run', opts.app, 'MacOS/GravityMark'))
            self.assertEqual((args.gpu, args.native_imports, args.msl23), ('4060', native, True))
            self.assertEqual((args.prefer_performance_cores, args.profile_blocks), (native, native))
            self.assertTrue(args.no_libcxx)
            self.assertIs(args.high_qos, native)
            self.assertEqual((args.buffer_mib, args.texture_handles), (5120, 16384))

    def test_render_capture_keeps_requested_versions(self):
        from unittest.mock import patch
        opts = SimpleNamespace(app=Path('Demo.app'), gpu='4060', native_imports=True, backend=None,
                               timeout=3000, progress=30, prefer_performance_cores=True, profile_blocks=False,
                               capture_msl=Path('requests'), engine=Path('engine'))
        cmd = command(opts, Path('run.json'))
        args = parser().parse_args(cmd[:cmd.index('--')])
        self.assertEqual(args.capture_msl, opts.capture_msl.resolve())
        self.assertEqual(args.engine, opts.engine.resolve())
        self.assertTrue(args.msl23)
        worker = dict(distinctSources=244, mslVersions={'1.2': 4, '2.3': 290}, versionFallbacks=290)
        rows = {(i,): (dict(version='1.2' if i < 4 else '3.0', fastMath=True, definitions=[]), b'x')
                for i in range(244)}
        meta = dict(sources=244, bytes=244, requests=244, sha256='0'*64)
        with patch('metal_requests.read_requests', return_value=(rows, range(44))):
            check_shaders(opts, dict(metalCapture=meta), worker)
            rows[(4,)][0]['version'] = '2.3'
            with self.assertRaises(ValueError):
                check_shaders(opts, dict(metalCapture=meta), worker)
        with self.assertRaises(ValueError):
            check_shaders(opts, {}, worker)
        opts.metal_manifest, opts.manifest_sha256 = Path('trusted.json'), 'a'*64
        with self.assertRaises(ValueError):
            command(opts, Path('run.json'))

    def test_exact_render_manifest(self):
        from unittest.mock import patch
        opts = SimpleNamespace(app=Path('Demo.app'), gpu='4060', native_imports=True, backend=None,
                               timeout=3000, progress=30, prefer_performance_cores=True, profile_blocks=False,
                               metal_manifest=Path('trusted/manifest.json'), manifest_sha256='C'*64)
        cmd = command(opts, Path('run.json'))
        self.assertNotIn('--msl23', cmd)
        self.assertEqual(cmd[cmd.index('--') + 1:], BENCHMARK_ARGV[1:])
        args = parser().parse_args(cmd[:cmd.index('--')])
        self.assertEqual(args.manifest_sha256, 'c'*64)
        self.assertEqual(args.metal_manifest, opts.metal_manifest.resolve())
        execution = dict(metalManifestSha256=args.manifest_sha256)
        worker = dict(acceptedLibraries=294, mslRequests=294, distinctSources=244,
                      manifestHits=294, diskCacheHits=0, manifestMisses=0,
                      mslVersions={'1.2': 4, '3.0': 290}, versionFallbacks=0)
        with patch('metal_manifest.load', return_value=range(244)):
            check_shaders(opts, execution, worker)
            export = dict(worker, mslVersions={'1.2': 4, '3.0': 312}, acceptedLibraries=316,
                          mslRequests=316, manifestHits=316)
            with self.assertRaises(ValueError):
                check_shaders(opts, execution, export)
            opts.reference = True
            check_shaders(opts, execution, export)
            with self.assertRaises(ValueError):
                check_shaders(opts, execution, worker)
            opts.reference = False
            for k, v in [('manifestHits', 293), ('manifestMisses', 1), ('versionFallbacks', 1),
                         ('diskCacheHits', 1), ('distinctSources', 243), ('acceptedLibraries', 293),
                         ('mslVersions', {'2.3': 290, '1.2': 4}), ('mslVersions', {'3.0': 290})]:
                with self.assertRaises(ValueError):
                    check_shaders(opts, execution, dict(worker, **{k: v}))
            with self.assertRaises(ValueError):
                check_shaders(opts, {}, worker)
        opts.manifest_sha256 = None
        with self.assertRaises(ValueError):
            command(opts, Path('run.json'))
        opts.metal_manifest = None
        with self.assertRaises(ValueError):
            check_shaders(opts, execution, worker)

    def test_diagnostic_captures_respect_readback_cadence_and_scene_hash(self):
        from general_graphics import capture_selection, check_captures
        from PIL import Image
        self.assertEqual(capture_selection([65, 2, 1], 64), [1, 2, 65])
        for numbers in ([65, 65], [0], [-1], [False], [3], [1000000], list(range(1, 34))):
            with self.assertRaisesRegex(ValueError, '32 unique'):
                capture_selection(numbers, 64)
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            (dest/'captures').mkdir()
            pic = Image.frombytes('RGBA', (1920, 1080), self.varied, 'raw', 'BGRA')
            image = dest/'captures/scene-2.png'
            pic.save(image)
            report = dict(capturedScenes=[2], sampleEvery=64, scenePresentations=[
                {}, dict(bgraSha256=hashlib.sha256(self.varied).hexdigest())])
            check_captures(dest, report, [2])
            with self.assertRaisesRegex(ValueError, 'selection'):
                check_captures(dest, report, [])
            with self.assertRaisesRegex(ValueError, 'missing'):
                check_captures(dest, dict(report, capturedScenes=[65]), [65])
            pic.paste((1, 2, 3, 4), (0, 0, 100, 100))
            pic.save(image)
            with self.assertRaisesRegex(ValueError, 'changed diagnostic capture'):
                check_captures(dest, report, [2])

    def test_capture_ms_uses_the_first_available_readback(self):
        from general_graphics import capture_times, check_captures, elapsed_selection
        from PIL import Image

        self.assertEqual(capture_times([950, 0, 50, 51], []), [0, 50, 51, 950])
        for times in ([2, 2], [-1], [1000000], [False], [1.0], list(range(33))):
            with self.assertRaisesRegex(ValueError, '32 unique'):
                capture_times(times, [])
        with self.assertRaisesRegex(ValueError, 'choose'):
            capture_times([50], [2])

        obs = Evidence(swapchain=True, sample_every=4)
        obs.log.times['Starting 1920x1080 Metal Benchmark'] = 10.1
        obs.capture_ms = [0, 50, 51, 950]
        obs.capture = SimpleNamespace(candidates=[])
        for i, stamp in enumerate([10.14, 10.15, 10.16, 10.5, 11.05, 11.09], 1):
            obs.capture.candidates.append(dict(elapsedSeconds=stamp, variedInterior=False,
                                               bgraSha256=hashlib.sha256(self.varied).hexdigest()))
            if i in (1, 2, 5):
                obs.keep(self.varied)
        # Two targets can resolve to a single frame. Never introduce extra readbacks.
        self.assertEqual(obs.capture_at, [1, 2, 5])
        self.assertEqual(list(obs.diagnostics), [1, 2, 5])
        report = dict(capturedScenes=obs.capture_at, captureMs=obs.capture_ms, sampleEvery=4,
                      milestones=obs.log.times, scenePresentations=obs.capture.candidates)
        self.assertEqual(elapsed_selection(obs.capture_ms, report), [1, 2, 5])
        with self.assertRaisesRegex(ValueError, 'not reached'):
            elapsed_selection([951], report)
        with self.assertRaisesRegex(ValueError, 'timestamps'):
            elapsed_selection([0], dict(report, milestones={}))
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            (dest/'captures').mkdir()
            for n, raw in obs.diagnostics.items():
                Image.frombytes('RGBA', (1920, 1080), raw, 'raw', 'BGRA').save(
                    dest/'captures'/f'scene-{n}.png')
            check_captures(dest, report, [], [50, 51, 950, 0])
            with self.assertRaisesRegex(ValueError, 'capture times'):
                check_captures(dest, report, [1, 2, 5])
            with self.assertRaisesRegex(ValueError, 'capture times'):
                check_captures(dest, report, [], [0, 50, 52, 950])
            with self.assertRaisesRegex(ValueError, 'selection'):
                check_captures(dest, dict(report, capturedScenes=[1, 5]), [], obs.capture_ms)

    def test_frame_selection_and_encoded_levels(self):
        from PIL import Image
        scenes = [dict(elapsedSeconds=x, variedInterior=x != 26) for x in (1, 25, 26, 27, 52, 77, 102, 127, 152, 177)]
        self.assertEqual(selected(scenes), [1, 4, 5, 6, 7, 8, 9])
        picture = Image.new('RGBA', (1920, 1080), (255, 255, 255, 0))
        picture.paste((0, 0, 0, 255), (240, 135, 1680, 945))
        for i, c in enumerate((3, 4, 249, 250, 255)):
            picture.putpixel((240+i, 135), (c, c, c, 255))
        self.assertEqual(image_stats(picture), dict(interiorColors=6, interiorLitPixels=4, nearWhite=2,
                                                     white=1, lumaSum=761))

    def test_recheck_sample_series(self):
        from PIL import Image
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)
            report = dict(sceneOrdinal=1, frameSamples=[], scenePresentations=[])
            for ordinal, data in enumerate((self.varied, self.varied[::-1]), 1):
                pic = Image.frombytes('RGBA', (1920, 1080), data, 'raw', 'BGRA')
                pic.save(dest/('scene.png' if ordinal == 1 else 'scene-2.png'))
                stats = image_stats(pic)
                report['scenePresentations'].append(dict(elapsedSeconds=ordinal*25, pixelFormat=80,
                    variedInterior=True, bgraSha256=hashlib.sha256(data).hexdigest(),
                    interiorColors=stats['interiorColors'], interiorLitPixels=stats['interiorLitPixels']))
                report['frameSamples'].append(dict(ordinal=ordinal, **stats))
            inspect_series(dest, report)
            with self.assertRaisesRegex(ValueError, 'sequence'):
                inspect_series(dest, dict(report, frameSamples=report['frameSamples'][:1]))
            report['frameSamples'][-1]['white'] += 1
            with self.assertRaisesRegex(ValueError, 'changed scene'):
                inspect_series(dest, report)
            report['frameSamples'][-1]['white'] -= 1
            report['scenePresentations'][-1]['bgraSha256'] = '0'*64
            with self.assertRaisesRegex(ValueError, 'changed scene'):
                inspect_series(dest, report)

    def make_observer(self, parallel):
        self.vm.stdout = ProgressLog()
        self.vm.top = HEAP + 1024
        self.vm.metal_abi = SimpleNamespace(buffer_bytes=32, texture_bytes=48)
        self.vm.encoder.frame = self.varied
        observer = Evidence(native_pixels=True, parallel=parallel)
        observer.capture = SceneCapture(self.vm, benchmark=True, verbose=False)
        self.addCleanup(observer.close)
        return observer

    def test_window_uses_scene_readbacks_and_closes_without_a_score(self):
        from general_graphics import PreviewClosed
        import sys
        from unittest.mock import Mock, patch
        obs = self.make_observer(True)
        obs.window = True
        self.vm.window = None
        self.vm.objects = {
            71: ('NSWindow', dict(visible=False, frame=()), 1),
            72: ('TestWindow', dict(visible=True, frame=(0, 0, 1920, 1080)), 1),
        }
        self.vm.objc = SimpleNamespace(inherits=lambda k, base: base == 'NSWindow' and k == 'TestWindow')
        preview = Mock(closed=False)
        factory = Mock(return_value=preview)
        observed = []
        preview.poll.side_effect = lambda: observed.append(
            len(obs.capture.candidates) + int(obs.pending is not None))
        with patch.dict(sys.modules, window=SimpleNamespace(Window=factory)):
            obs.present(self.frame, self.varied)
            factory.assert_not_called()
            self.start()
            for i, raw in enumerate((self.varied, self.varied[::-1])):
                obs.capture.complete(scene())
                obs.present(dict(self.frame, presented=i+1), raw)
                self.assertIs(preview.present.call_args.args[0], raw)
            obs.drain()
            factory.assert_called_once_with(self.vm, visible=True)
            preview.attach.assert_called_once_with(72)
            preview.reveal_preview.assert_called_once_with()
            self.assertEqual(observed, [1, 2])
            self.assertFalse(preview.input_enabled)
            self.assertEqual((preview.present.call_count, obs.window_frames), (2, 2))
            preview.closed = True
            obs.capture.complete(scene())
            with self.assertRaises(PreviewClosed):
                obs.present(dict(self.frame, presented=3), self.varied)
            self.assertEqual((preview.present.call_count, obs.window_frames), (2, 2))

    def test_window_reveal_keeps_every_frame_for_both_paths(self):
        from unittest.mock import Mock, patch
        for vulkan in (False, True):
            obs = Evidence(window=True, swapchain=vulkan, reveal_at=5)
            obs.capture = SimpleNamespace(started=True)
            preview = obs.preview = Mock()
            preview.preview_visible.return_value = False
            vm = Mock()
            with patch.object(obs, 'prepare_window'):
                for n in range(1, 9):
                    if vulkan:
                        preview.present_gpu.return_value = dict(frame=n, mode='fifo', width=32, height=18)
                        _, read = obs.present_gpu(vm, dict(device=1), 2)
                        self.assertTrue(read)
                    else:
                        obs.display(vm, self.varied)
                    self.assertEqual(obs.window_frames, n)
                    self.assertEqual(preview.show_presented_preview.call_count, int(n >= 5))
                preview.reveal_preview.assert_not_called()
                self.assertEqual(obs.data['windowRevealAt'], 5)
                self.assertEqual((preview.present_gpu if vulkan else preview.present).call_count, 8)

    def test_automatic_reveal_applies_to_both_paths_after_first_readback(self):
        from general_graphics import check_window
        from unittest.mock import Mock, patch
        import sys
        for vulkan in (False, True):
            for first, show in ((1.081, 1), (3.9999, 1), (4., 5), (5.338, 5)):
                with self.subTest(vulkan=vulkan, first=first):
                    obs = Evidence(window=True, swapchain=vulkan, sample_every=64 if vulkan else 1)
                    obs.capture = SimpleNamespace(started=True, candidates=[])
                    obs.log.times['Starting 1920x1080 Metal Benchmark'] = 20.375
                    vm = SimpleNamespace(objects={5: ('NSWindow', dict(visible=True, frame=()), 1)},
                                         objc=SimpleNamespace(inherits=lambda *a: True), window=None,
                                         handle=lambda *args: 1)
                    obs.capture.vm = vm
                    preview = Mock(closed=False)
                    preview.preview_visible.return_value = False
                    factory = Mock(return_value=preview)

                    def observe(cap, frame, raw):
                        cap.candidates.append(dict(elapsedSeconds=20.375+first+.04*len(cap.candidates)))

                    def snapshot(frame):
                        return dict(elapsedSeconds=20.375+first+.04*len(obs.capture.candidates))

                    obs.capture.snapshot = snapshot
                    obs.capture.publish = lambda stats, pixels: obs.capture.candidates.append(stats)
                    with patch.dict(sys.modules, window=SimpleNamespace(Window=factory)), \
                            patch.object(obs, 'observe_scene', observe):
                        for i in range(1, 7):
                            frame = dict(self.frame, presented=i)
                            read = True
                            if vulkan:
                                preview.present_gpu.return_value = dict(frame=i, mode='immediate',
                                                                         width=1280, height=720)
                                info, read = obs.present_gpu(vm, dict(device=1), 2)
                                self.assertEqual(read, i <= 2)
                                frame.update(swapchain=info, readback=read)
                                if not read:
                                    del frame['blitStatus']
                            obs.present(frame, self.varied if read else None)
                            shown = preview.show_presented_preview.call_count + preview.reveal_preview.call_count
                            self.assertEqual(shown, int(i >= show))
                    self.assertEqual(factory.call_args.kwargs['visible'], show == 1 and not vulkan)
                    self.assertEqual((preview.present_gpu if vulkan else preview.present).call_count, 6)
                    data = dict(obs.data, milestones=obs.log.times, windowFrames=6,
                                scenePresentations=obs.capture.candidates)
                    self.assertIs(data['windowAutoReveal'], True)
                    self.assertEqual(data.get('windowRevealAt', 1), show)
                    check_window(data, required=True)
                    with self.assertRaisesRegex(ValueError, 'visible'):
                        check_window(dict(data, windowRevealAt=6))
                    with self.assertRaisesRegex(ValueError, 'conflicting'):
                        check_window(data, reveal_at=1)

    def test_automatic_reveal_rejects_invalid_timing_and_offscreen_metadata(self):
        from general_graphics import check_window, opening_reveal
        for a, b in [(None, 1), (1, False), (-1, 3), (1, 0), (0, float('nan')), (3, float('inf'))]:
            with self.assertRaisesRegex(ValueError, 'invalid opening'):
                opening_reveal({'Starting 1920x1080 Metal Benchmark': a}, [dict(elapsedSeconds=b)])
        with self.assertRaisesRegex(ValueError, 'reveal'):
            check_window(dict(windowAutoReveal=True))
        with self.assertRaisesRegex(ValueError, 'reveal'):
            check_window(dict(windowAutoReveal=1, windowFrames=1, scenePresentations=[{}]))

    def test_export_presents_are_outside_timing(self):
        from general_graphics import total_presents
        self.assertEqual(total_presents(dict(presented=30)), 30)
        self.assertEqual(total_presents(dict(presented=30, exportPresents=1)), 31)
        for value in (-1, True, 2.0):
            with self.assertRaisesRegex(ValueError, 'post-benchmark'):
                total_presents(dict(presented=30, exportPresents=value))

    def test_window_cancellation_fails_without_saving_a_score(self):
        import general_graphics as gg
        from unittest.mock import patch

        def cancel(args, observer):
            self.assertTrue(observer.window)
            report = Path(args[args.index('--report')+1])
            report.write_text('{"status":"blocked","stop":{"kind":"PreviewClosed"}}', encoding='utf-8')
            return 125

        with tempfile.TemporaryDirectory() as folder:
            opts = SimpleNamespace(app=Path('Demo.app'), save=Path(folder)/'run', gpu='4060',
                                   native_imports=False, backend=None, timeout=30, progress=1,
                                   prefer_performance_cores=False, profile_blocks=False, window=True)
            with patch.object(gg, 'hashes', return_value=gg.EXPECTED), patch.object(gg, 'launch', cancel):
                with self.assertRaisesRegex(ValueError, 'Window closed before completion'):
                    gg.run(opts)
            self.assertEqual([p.name for p in opts.save.iterdir()], ['execution.json'])

    def test_rejected_timing_preserves_clocks_without_a_verified_summary(self):
        import json
        from benchmark_result import OUTPUT, TIMING, fixture
        from general_graphics import save_timing
        data = fixture()
        data['scenePresentations'][0]['elapsedSeconds'] -= 15
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder)
            with self.assertRaisesRegex(ValueError, 'align'):
                save_timing(dest, data, 'private text\n' + OUTPUT, TIMING)
            self.assertNotIn('private text', (dest/'messages.txt').read_text())
            self.assertEqual((dest/'times.txt').read_bytes(), TIMING)
            self.assertEqual(json.loads((dest/'unverified-elapsed.json').read_bytes()),
                             [s['elapsedSeconds'] for s in data['scenePresentations']])
            self.assertFalse((dest/'summary.json').exists())

    def test_window_evidence_requires_all_scene_frames(self):
        from general_graphics import check_window
        data = dict(scenePresentations=[{}, {}])
        check_window(data)
        check_window(dict(data, windowFrames=2), required=True)
        check_window(dict(data, windowFrames=2, windowRevealAt=2), required=True, reveal_at=2)
        for n in (1, 3, False, 2.0):
            with self.assertRaisesRegex(ValueError, 'visible'):
                check_window(dict(data, windowFrames=2, windowRevealAt=n), required=True, reveal_at=2)
        with self.assertRaisesRegex(ValueError, 'reveal'):
            check_window(dict(data, windowRevealAt=2))
        for args in (dict(reveal_at=2), dict(reveal_at=0, window=True), dict(reveal_at=121, swapchain=True)):
            with self.assertRaisesRegex(ValueError, 'reveal'):
                Evidence(**args)
        from graphics_summary import summarize
        with self.assertRaisesRegex(ValueError, 'offscreen'):
            summarize(dict(data, windowFrames=2), {}, {}, '', '')
        with self.assertRaisesRegex(ValueError, 'incomplete Win32'):
            check_window(data, required=True)
        for count in (True, 0, 1, 2.0, 3, None):
            with self.assertRaisesRegex(ValueError, 'incomplete Win32'):
                check_window(dict(data, windowFrames=count))

    def test_parallel_validation_matches_synchronous_order_and_sampling(self):
        expected = None
        frames = [self.varied, self.varied[::-1], self.varied[4:]+self.varied[:4]]
        for parallel in (False, True):
            obs = self.make_observer(parallel)
            cap = obs.capture
            cap.complete(scene())
            obs.present(self.frame, self.varied)
            self.assertIsNone(obs.pending)
            self.assertFalse(cap.candidates)
            self.start()
            for i, raw in enumerate(frames):
                self.vm.top = HEAP + i
                self.vm.metal_abi.buffer_bytes = i+1
                self.vm.stdout.start -= 26
                cap.complete(scene())
                frame = dict(self.frame, presented=i+1, pixelFormat=80+(i % 2))
                obs.present(frame, raw)
                frame.update(presented=0, pixelFormat=0)
                self.assertEqual(len(cap.candidates), i+1-int(parallel and i > 0))
                self.assertEqual(obs.pending is not None, parallel and i > 0)
            self.vm.top = HEAP+100
            obs.close()
            self.assertIsNone(obs.executor)
            self.assertIsNone(obs.pending)
            self.assertEqual(obs.worker_frames, 2 if parallel else 0)
            self.assertEqual(obs.scene, frames[1])
            self.assertEqual(list(obs.samples), [2, 3])
            self.assertEqual([c['guestHeapBytes'] for c in cap.candidates], [0, 1, 2])
            self.assertEqual([c['bgraSha256'] for c in cap.candidates],
                             [hashlib.sha256(raw).hexdigest() for raw in frames])
            for item in cap.candidates:
                del item['elapsedSeconds']
            if parallel:
                self.assertEqual(cap.candidates, expected)
            expected = cap.candidates

    def test_parallel_validation_rejects_mutable_or_short_readbacks_and_propagates_errors(self):
        def broken(*args):
            raise RuntimeError('observer failure')

        obs = self.make_observer(True)
        cap = obs.capture
        self.start()
        cap.complete(scene())
        obs.present(self.frame, self.varied)
        for raw in (bytearray(self.varied), self.varied[:-1]):
            with self.assertRaisesRegex(ValueError, 'immutable'):
                obs.present(self.frame, raw)
        cap.pixel_stats = broken
        cap.complete(scene())
        obs.present(self.frame, self.varied)
        with self.assertRaisesRegex(RuntimeError, 'observer failure'):
            obs.close()
        self.assertIsNone(obs.executor)
        self.assertIsNone(obs.pending)
        self.assertIsNone(obs.capture)
        self.assertEqual(len(cap.candidates), 1)

    def test_observer_rejects_loading_frames_and_keeps_first_real_scene(self):
        obs = Evidence()
        self.vm.stdout = ProgressLog()
        self.vm.top = HEAP + 1024
        self.vm.metal_abi = SimpleNamespace(buffer_bytes=32, texture_bytes=48)
        obs.capture = SceneCapture(self.vm, benchmark=True, verbose=False)
        self.vm.encoder.frame = self.varied
        obs.capture.complete(scene())
        obs.present(self.frame, self.varied)
        self.assertIsNone(obs.scene)
        self.start()
        obs.capture.complete(scene())
        obs.present(self.frame, self.varied)
        self.assertIsNone(obs.scene)
        varied = self.varied[::-1]
        obs.capture.complete(scene())
        obs.present(self.frame, varied)
        self.assertEqual((obs.scene, obs.data['sceneOrdinal']), (varied, 2))
        self.assertEqual(list(obs.samples), [2])
        self.vm.stdout.start -= 26
        obs.capture.complete(scene())
        obs.present(dict(self.frame, pixelFormat=81), self.varied[4:] + self.varied[:4])
        self.assertEqual(list(obs.samples), [2, 3])
        self.assertEqual(obs.capture.candidates[-1]['pixelFormat'], 81)
        self.assertEqual((obs.scene, obs.data['sceneOrdinal']), (varied, 2))
        for key, value in [('width', 1280), ('height', 720), ('status', 5), ('blitStatus', 5)]:
            obs.capture.complete(scene())
            with self.assertRaisesRegex(ValueError, 'invalid scene frame'):
                obs.present({**self.frame, key: value}, varied)

    def test_initialization(self):
        self.tracker.complete(scene())
        self.tracker.present(self.frame, b'loading')
        self.assertEqual(self.tracker.candidates, [])
        self.start()
        self.tracker.complete(state(Record(op=3, a=1, b=3), Record(op=38)))
        self.tracker.present(self.frame, b'another nonuniform loading frame')
        self.assertEqual(self.tracker.candidates[-1]['mrtDraws'], 0)

    def test_progress_is_line_based_and_deduplicated(self):
        log = ProgressLog()
        log.extend(b'M: time: Creating Scene')
        self.assertFalse(log.times)
        log.extend(b'Manager\r\nother output\nCreating Scene\nCreating Scene\n')
        self.assertEqual(list(log.times), ['Creating SceneManager', 'Creating Scene'])
        self.assertIn(b'other output\n', log)

    def test_record_diagnostics(self):
        tex = dict(width=32, height=16, pixelFormat=70, device=999)
        extra = Record(op=47, a=300, slot=1)
        extra.args[2], extra.args[11] = 1, 2
        records = [extra, Record(op=3, a=301), Record(op=23, a=302), Record(op=38)]
        self.vm.encoder.active = {10: set()}
        self.vm.objects = {10: ('MTLCommandBuffer', dict(status=0, records=records), 1),
                           11: ('MTLTexture', tex, 1)}
        self.vm.metal_abi = SimpleNamespace(textures={11: 300}, buffers={12: dict(handle=302, size=64)})
        failure = RuntimeError('command 3 (opcode 38): invalid draw')
        context = failed_record(self.vm, failure)['context']
        self.assertEqual(context[0], dict(index=0, op=47, slot=1, level=1, slice=2,
                                          a=dict(width=32, height=16, pixelFormat=70)))
        self.assertEqual(context[2]['a'], dict(bufferBytes=64))
        self.assertIsNone(failed_record(self.vm, ValueError('some other error')))
        self.vm.encoder.active[20] = set()
        self.vm.objects[20] = self.vm.objects[10]
        self.assertIsNone(failed_record(self.vm, failure))

    def test_no_scene_on_stale_frame_or_failed_readback(self):
        self.start()
        self.vm.encoder.frame = self.varied
        self.tracker.complete(scene())
        self.tracker.present(self.frame, self.vm.encoder.frame)
        self.assertTrue(self.tracker.candidates[-1]['variedInterior'])
        self.tracker.loading_hash = None
        for key, value in [('width', 1280), ('height', 720), ('status', 5), ('blitStatus', 5)]:
            self.tracker.complete(scene())
            self.tracker.present({**self.frame, key: value}, self.varied)
        self.assertEqual(len(self.tracker.candidates), 5)

    def test_title_over_black_and_blank_center(self):
        self.start()
        edge = 1920 * 100 * 4
        self.tracker.limit = 3
        for center in (b'\0\0\0\xff', b'\xff\xff\xff\xff'):
            self.tracker.complete(scene())
            self.tracker.present(self.frame, self.varied[:edge] + center*(1920*880) + self.varied[-edge:])
            self.assertFalse(self.tracker.candidates[-1]['variedInterior'])
        self.tracker.complete(scene())
        with self.assertRaisesRegex(RuntimeError, 'presentation limit'):
            self.tracker.present(self.frame, b'truncated')

    def test_indirect_groups_preserve_every_draw_and_attachment_transition(self):
        from array import array
        from metal_abi import DrawCommands
        self.start()
        records = DrawCommands(scene()['records'][:-1])
        offsets = memoryview(array('Q', [0, 20, 40]*101))
        records.indirect(records[-1], offsets)
        records.extend([Record(op=4), Record(op=3, a=1), Record(op=45)])
        records.indirect(records[-1], offsets)
        records.extend([Record(op=37), Record(op=4)])
        reference = SceneCapture(self.vm)
        reference.complete(state(*records))
        self.tracker.complete(dict(records=records))
        self.assertEqual(self.tracker.stats, reference.stats)
        self.assertEqual(self.tracker.stats['mrtDraws'], 304)
        self.assertEqual(self.tracker.stats['indirectDraws'], 608)
        self.assertEqual(self.tracker.stats['draws'], 609)

    def test_preceding_presentation_cannot_supply_compute(self):
        self.start()
        self.tracker.complete(state(Record(op=2), Record(op=19), Record(op=4)))
        self.tracker.present(self.frame, b'one')
        self.tracker.complete(state(*scene()['records'][4:]))
        self.tracker.present(self.frame, self.varied)
        self.assertEqual(self.tracker.candidates[-1]['dispatches'], 0)

    def test_scene_across_multiple_submissions(self):
        self.start()
        commands = scene()['records']
        self.tracker.complete(state(*commands[:4]))
        self.tracker.complete(state(*commands[4:]))
        with self.assertRaises(FrameCaptured):
            self.tracker.present(self.frame, self.varied)
        proof = self.tracker.candidates[-1]
        self.assertEqual(proof['submissions'], 2)
        self.assertEqual(proof['dispatches'], 1)
        self.assertEqual(proof['computeBarriers'], 1)
        self.assertEqual(proof['indirectDraws'], 1)
        self.assertEqual(proof['mrtDraws'], 1)
        self.assertEqual(proof['maxColors'], 2)

    def test_full_pass_continues_past_both_capture_stops(self):
        self.vm.stdout = ProgressLog()
        self.vm.top = HEAP + 640
        self.vm.metal_abi = SimpleNamespace(buffer_bytes=32, texture_bytes=48)
        self.tracker = SceneCapture(self.vm, limit=1, benchmark=True)
        self.start()
        for index in range(3):
            self.tracker.complete(scene())
            self.tracker.present(dict(self.frame, presented=318 + index), self.varied)
        self.assertEqual(len(self.tracker.candidates), 3)
        for item in self.tracker.candidates:
            self.assertTrue(item['variedInterior'])
            self.assertEqual(item['draws'], 1)
            self.assertEqual(item['guestHeapBytes'], 640)
            self.assertLessEqual(item['elapsedSeconds'], time.monotonic() - self.vm.stdout.start + .001)


if __name__ == '__main__':
    unittest.main()
