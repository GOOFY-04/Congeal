"""Synthetic parser tests. These fixtures are never input to the benchmark runner."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gravitymark_result import (  # noqa: E402
    frame_pacing, frame_times, result_from_log, result_lines, scene_work, verified_metrics,
)


OUTPUT = """M:  2:08.111: Starting 1920x1080 Metal Benchmark
M:  2:08.121: Close when finished
M:  2:08.123: Count: 1
M:  3:48.125: Benchmark Finished
M:  3:48.126: API: Metal
M:  3:48.127: Platform: macOS
M:  3:48.128: Resolution: 1920x1080
M:  3:48.129: Antialiasing: Temporal
M:  3:48.130: Asteroids: 1,000,000
M:  3:48.131: Score: 2
M:  3:48.132: Time: 100.0 s
M:  3:48.133: FPS: 0.0
M:  4:10.100: GravityMark 1.89 Done
"""
TIMING = (b"      0:   128.000000  0.000000  0\n      1:   128.050000  0.050000  0\n"
          b"      2:   198.000000 69.950000  0\n      3:   228.000000 30.000000  1\n")


def fixture():
    frame = dict(variedInterior=True, indirectDraws=4, dispatches=1, mrtDraws=1, depthPasses=1)
    return dict(status='incomplete', exitCode=0, startupVerified=True, inputUnchanged=True,
                milestones={'Starting 1920x1080 Metal Benchmark': 128, 'Benchmark Finished': 228},
                creatingAsteroids=True, updatingScene=True, deferredLight={'ready': True},
                pipelineFailures=[], presented=26, elapsedSeconds=250, lastLoadingBgraSha256='a',
                scenePresentations=[dict(frame, presented=25, elapsedSeconds=197.95, bgraSha256='b'),
                                    dict(frame, presented=26, elapsedSeconds=227.95, bgraSha256='c')])


class FramePacing(unittest.TestCase):
    @staticmethod
    def times(values):
        total, lines = 0, []
        for index, delta in enumerate(values):
            total += delta
            lines.append(f'{index}: {total/1e6:.6f} {delta/1e6:.6f} 0')
        return ('\n'.join(lines)+'\n').encode('ascii')

    def test_skip_baselines_and_first_frame_but_keep_late_outliers(self):
        # Two ticks, then a slow first scene, then exactly 100 intervals.
        values = [0, 12_000, 12_000_000] + [17_000]*94 + [250_000]*4 + [1_000_000, 2_500_000]
        pacing = frame_pacing(self.times(values))
        self.assertEqual(pacing, dict(intervals=100, p95Us=250_000, p99Us=1_000_000,
                                     maxUs=2_500_000, atLeast250ms=6, atLeast1s=2))

    def test_first_and_last_percentile_boundaries(self):
        for count in (1, 2, 19, 20, 21, 99, 100, 101):
            with self.subTest(n=count):
                values = [0, 8_000, 3_000_000] + [16_500]*(count-1) + [1_050_000]
                pacing = frame_pacing(self.times(values))
                self.assertEqual(pacing['p95Us'], 1_050_000 if count < 20 else 16_500)
                self.assertEqual(pacing['p99Us'], 1_050_000 if count < 100 else 16_500)
                self.assertEqual(pacing['atLeast1s'], 1)
                self.assertEqual(pacing['atLeast250ms'], 1)

    def test_reject_incomplete_or_broken_frames(self):
        for raw in (self.times([0, 10_000, 2_000_000]), TIMING.replace(b'69.950000', b'60.950000')):
            with self.assertRaises(ValueError):
                frame_pacing(raw)


class BenchmarkResults(unittest.TestCase):
    def test_scene_counters_match_interval(self):
        data = fixture()
        data.update(startCounters=dict(submissions=10, dispatches=1, draws=20),
                    finishCounters=dict(submissions=12, dispatches=3, draws=30), sceneOrdinal=1)
        for s in data['scenePresentations']:
            s.update(draws=5, submissions=1, computeBarriers=9, maxColors=4,
                     interiorColors=65, interiorLitPixels=11664, bgraSha256='b'*64)
        totals = scene_work(data)
        self.assertEqual((totals['loadingPresents'], totals['scenePresents'], totals['distinctFrames'],
                          totals['indirectDraws'], totals['mrtDraws']), (24, 2, 1, 8, 2))
        for error in [dict(draws=4), dict(dispatches=0), dict(submissions=2), dict(mrtDraws=6),
                      dict(indirectDraws=-1), dict(maxColors=1), dict(interiorColors=60),
                      dict(interiorLitPixels=1), dict(bgraSha256='raw'), dict(presented=3)]:
            left, right = data['scenePresentations']
            with self.assertRaises(ValueError):
                scene_work(dict(data, scenePresentations=[left, dict(right, **error)]))
        with self.assertRaisesRegex(ValueError, 'first qualifying'):
            scene_work(dict(data, sceneOrdinal=2))

    def test_swapchain_samples_do_not_claim_full_readback(self):
        from gravitymark_result import needs_pixels
        data = fixture()
        self.assertEqual([i for i in range(1, 12) if needs_pixels(i, 4)], [1, 2, 5, 9])
        data.update(startCounters=dict(submissions=10, dispatches=1, draws=20),
                    finishCounters=dict(submissions=13, dispatches=4, draws=35),
                    sceneOrdinal=1, windowFrames=3, sampleEvery=4, presented=27)
        for i, s in enumerate(data['scenePresentations'], 1):
            s.update(draws=5, submissions=1, computeBarriers=9, maxColors=4, readback=True,
                     swapchain=dict(frame=i, generation=1, mode='immediate', width=1280, height=720),
                     interiorColors=65, interiorLitPixels=11664, bgraSha256=str(i)*64)
        blank = dict(presented=27, draws=5, submissions=1, computeBarriers=9, maxColors=4, readback=False,
                     dispatches=1, indirectDraws=4, mrtDraws=1, depthPasses=1,
                     swapchain=dict(frame=3, generation=2, mode='fifo', width=123, height=123))
        data['scenePresentations'].append(blank)
        totals = scene_work(data)
        self.assertEqual((totals['scenePresents'], totals['distinctFrames'], totals['variedFrames']), (3, 2, 2))
        for error in (dict(readback=True), dict(variedInterior=False), dict(bgraSha256='a'*64),
                      dict(swapchain={}), dict(swapchain=dict(blank['swapchain'], frame=2))):
            with self.assertRaises(ValueError):
                scene_work(dict(data, scenePresentations=data['scenePresentations'][:2]+[dict(blank, **error)]))
        for invalid in (0, 1, True, 2, 129):
            with self.assertRaises(ValueError):
                scene_work(dict(data, sampleEvery=invalid))

    def test_native_control_requires_native_messages(self):
        from gravitymark_result import windows_result
        control = OUTPUT.replace('Metal', 'Vulkan').replace('macOS', 'Windows')
        self.assertEqual(windows_result(control), result_from_log(OUTPUT))
        with self.assertRaises(ValueError):
            result_from_log(control)
        for invalid in (OUTPUT, control.replace('Windows', 'macOS'), control.replace('Vulkan', 'Direct3D12'),
                        control.replace('1,000,000', '100,000'), control.replace('Temporal', 'Off')):
            with self.assertRaises(ValueError):
                windows_result(invalid)

    def test_keeps_guest_rounding(self):
        result = verified_metrics(fixture(), OUTPUT, TIMING)
        self.assertEqual(result['score'], 2)
        self.assertEqual(result['fps'], 0.0)
        self.assertEqual(result['benchmarkSeconds'], 100.0)
        self.assertEqual(result['frameTimes']['timestamps'], 4)
        self.assertEqual(result['frameTimes']['intervals'], 3)
        self.assertEqual(result['frameTimes']['passIndices'], [0, 1])
        self.assertEqual(result['frameTimes']['deltaSum'], 100.0)
        self.assertEqual(result_from_log(OUTPUT.replace('Score: 2', 'Score: 0'))['score'], 0)

    def test_ignores_progress_before_start(self):
        self.assertEqual(result_from_log('Score: 111\nFPS: 1.1\n' + OUTPUT), result_from_log(OUTPUT))

    def test_diagnostic_messages_omit_guest_text(self):
        original = 'Score: 111\n' + OUTPUT.replace('Close when finished', 'Private details: no')
        clean = result_lines(original + 'Host name\n')
        self.assertEqual(result_from_log(clean), result_from_log(OUTPUT))
        self.assertEqual(result_lines(clean), clean)
        self.assertEqual(len(clean.splitlines()), 12)
        self.assertNotRegex(clean, r'Private|Host name|111|M: ')
        with self.assertRaises(ValueError):
            result_lines(original.replace('Score: 2', 'Score: 22\nScore: 3'))

    def test_incomplete_or_ambiguous_log(self):
        for log in (OUTPUT * 2, OUTPUT.split('Benchmark Finished')[0],
                    OUTPUT.replace('Finished', 'Canceled'), OUTPUT + 'Benchmark Canceled\n',
                    OUTPUT.replace('Count: 1', 'Count: 2'), OUTPUT.replace('Score:', 'SCORE:'),
                    OUTPUT.replace('FPS:', 'No FPS:'), OUTPUT.replace('Score:', 'Score: 5\nScore:'),
                    OUTPUT.replace('macOS', 'Windows'), OUTPUT.replace('1,000,000', '100,000'),
                    OUTPUT.replace('1920x1080', '1280x720'), OUTPUT.replace('Done', 'Aborted'),
                    OUTPUT.replace('100.0 s', '0.0 s'), OUTPUT.replace('FPS: 0.0', 'FPS: nan')):
            with self.subTest(log=log), self.assertRaises(ValueError):
                result_from_log(log)

    def test_timing_format(self):
        for raw in (b'', b'bad', TIMING + TIMING, TIMING.replace(b'1:', b'7:'),
                    TIMING.replace(b'198.', b'049.'), TIMING.replace(b'30.0', b'90.0'),
                    TIMING.replace(b'69.950000  0', b'69.950000  2'), TIMING + b'\xff'):
            with self.subTest(timing=raw), self.assertRaises(ValueError):
                frame_times(raw)

    def test_rejects_aborted_or_mismatched_run(self):
        for changes in (dict(exitCode=1), dict(status='blocked'), dict(inputUnchanged=False),
                        dict(startupVerified=False), dict(scenePresentations=[]), dict(presented=27),
                        dict(pipelineFailures=['failed']), dict(elapsedSeconds=90), dict(milestones={})):
            with self.subTest(change=changes), self.assertRaises(ValueError):
                verified_metrics({**fixture(), **changes}, OUTPUT, TIMING)
        data = fixture()
        for scene in data['scenePresentations']:
            scene['variedInterior'] = False
        with self.assertRaises(ValueError):
            verified_metrics(data, OUTPUT, TIMING)
        for log in (OUTPUT.replace('100.0 s', '99.0 s'), OUTPUT.replace('FPS: 0.0', 'FPS: 2.0')):
            with self.assertRaises(ValueError):
                verified_metrics(fixture(), log, TIMING)
        with self.assertRaises(ValueError):
            verified_metrics(fixture(), OUTPUT, TIMING.split(b'      3:')[0])

    def test_rejects_unrelated_frame_times_even_when_duration_matches(self):
        data = fixture()
        data['scenePresentations'][0]['elapsedSeconds'] -= 15
        with self.assertRaisesRegex(ValueError, 'align'):
            verified_metrics(data, OUTPUT, TIMING)
        data = fixture()
        data['scenePresentations'][-1]['elapsedSeconds'] = 228.2
        with self.assertRaisesRegex(ValueError, 'order'):
            verified_metrics(data, OUTPUT, TIMING)


class RepeatedResults(unittest.TestCase):
    """Validate the recorded series offline. Mutations never enter the runner."""
    def setUp(self):
        import json
        from graphics_repeats import ROOT
        self.doc = json.loads((ROOT/'docs/GravityMark-Runs.json').read_bytes())
        self.rows = [None, *[r for r in self.doc['runs'] if r['mslCeiling'] is None]]

    def reject(self, reason):
        from graphics_repeats import lines
        with self.assertRaisesRegex(ValueError, reason):
            list(lines(self.doc))

    def test_matched_starts_balance_order_and_keep_main_cpu_separate(self):
        from graphics_repeats import matched, groups, steady
        before, after = matched(self.doc, groups(self.doc)).values()
        self.assertEqual([self.rows.index(a) - self.rows.index(b)
                          for a, b in zip(before, after, strict=True)], [-1, 1, 1, -1])
        w = dict(scenePresents=4, hostThreadNanoseconds=21_500_000,
                 firstFrameHostThreadNanoseconds=20_000_000)
        self.assertEqual(steady(w, 'hostThread'), .5)
        w['firstFrameHostThreadNanoseconds'] += 2_000_000
        with self.assertRaisesRegex(ValueError, 'hostThread'):
            steady(w, 'hostThread')

    def test_duplicate_timing_evidence(self):
        self.rows[59]['timesSha256'] = self.rows[37]['timesSha256']
        self.reject('duplicate timesSha256')

    def test_wrong_backend_in_middle_of_series(self):
        self.rows[50]['backendSha256'] = self.rows[51]['backendSha256']
        self.reject('wrong factor binary')

    def test_wrong_engine_in_matched_control(self):
        self.rows[61]['engineSha256'] = self.rows[60]['engineSha256']
        self.reject('engineSha256')

    def test_worker_requires_background_frames(self):
        del self.rows[39]['measured']['validationWorkerFrames']
        self.reject('observer order')

    def test_unexpected_inline_route(self):
        self.rows[48]['inlineImportCalls'] = 8
        self.reject('inline imports')

    def test_missing_multi_draw(self):
        self.rows[52]['measured']['multiDrawIndirectCalls'] = 0
        self.reject('multi-draw coverage')

    def test_changed_cpu_policy(self):
        self.rows[14]['cpuPlacement']['selected'] -= 1
        self.reject('cpuPlacement')

    def test_changed_duration_or_frame_count(self):
        from graphics_summary import measured
        w = self.rows[47]
        for key, change in (('atLeast1s', 0), ('intervals', 1), ('maxUs', 1), ('p95Us', 999_999_999)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                measured(dict(w, pacing={**w['pacing'], key: change}))

    def test_engine_pairs_keep_the_same_validation_and_backend(self):
        self.rows[81]['nativeImportsSha256'] = self.rows[58]['nativeImportsSha256']
        self.reject('nativeImportsSha256')
        self.rows[81]['nativeImportsSha256'] = self.rows[82]['nativeImportsSha256']
        self.rows[79]['engineSha256'] = self.rows[75]['engineSha256']
        self.reject('engineSha256')
        self.rows[79]['engineSha256'] = self.rows[82]['engineSha256']
        self.rows[76]['measured']['validationWorkerFrames'] -= 1
        self.reject('engine pair conditions')

    def test_batch_pairs_balance_order_and_pin_both_binaries(self):
        from graphics_repeats import batch_pairs, groups
        before, after = batch_pairs(self.doc, groups(self.doc)).values()
        self.assertEqual([self.rows.index(a) - self.rows.index(b)
                          for a, b in zip(before, after, strict=True)], [-1, 1, 1, -1])
        for field in ('engineSha256', 'nativeImportsSha256', 'pixelStatsSha256', 'runtimeRevision'):
            with self.subTest(field=field):
                value = self.rows[87][field]
                self.rows[87][field] = self.rows[58].get(field)
                self.reject(field)
                self.rows[87][field] = value

    def test_batch_pairs_require_both_changes(self):
        for i in (84, 85, 87, 90):
            self.rows[i]['nativeImportsSha256'] = self.rows[83]['nativeImportsSha256']
        self.reject('new engine and bridge')

    def test_batch_pairs_reject_consistent_but_unrelated_binaries(self):
        for i in (84, 85, 87, 90):
            self.rows[i]['engineSha256'] = self.rows[75]['engineSha256']
        self.reject('unexpected compact binaries')

    def test_batch_pairs_reject_missing_evidence(self):
        w = self.rows[88]['measured']
        for field, reason in (('distinctFrames', 'batch pair conditions'),
                              ('batchedComputeBindings', 'batch pair conditions'),
                              ('validationWorkerFrames', 'batch pair conditions'),
                              ('firstFrameRecordNanoseconds', 'recordNanoseconds'),
                              ('packNanoseconds', 'packNanoseconds'),
                              ('commitNanoseconds', 'commitNanoseconds')):
            with self.subTest(field=field):
                original = w[field]
                w[field] = -1 if 'Nanoseconds' in field else 0
                self.reject(reason)
                w[field] = original

    def test_final_builds_use_same_observer_and_the_measured_runtime(self):
        from graphics_repeats import matched, batch_pairs, groups
        sets = groups(self.doc)
        before, after = matched(self.doc, sets, batch_pairs(self.doc, sets)).values()
        self.assertEqual([self.rows.index(a) - self.rows.index(b)
                          for a, b in zip(before, after, strict=True)], [-1, 1, 1, -1])
        self.rows[92]['pixelStatsSha256'] = self.rows[84]['pixelStatsSha256']
        self.reject('paired run conditions')
        del self.rows[92]['pixelStatsSha256']
        self.rows[98]['engineSha256'] = self.rows[83]['engineSha256']
        self.reject('engineSha256')
        self.rows[98]['engineSha256'] = self.rows[84]['engineSha256']
        self.rows[91]['backendSha256'] = self.rows[84]['backendSha256']
        self.reject('backendSha256')

    def test_per_run_timing_table_checks_order_and_precision(self):
        from graphics_summary import ROOT, verify_public
        text = (ROOT/'docs/Launcher.md').read_text(encoding='utf8')
        lines = text.splitlines()
        mark = next(i for i, line in enumerate(lines) if line.startswith('| Revision | HighQoS | First scene'))
        i = mark + 2
        with self.assertRaisesRegex(ValueError, 'timing table'):
            verify_public(self.doc, text.replace(lines[i], lines[i+1], 1))
        self.rows[87]['elapsedSeconds'] += .1
        with self.assertRaisesRegex(ValueError, 'timing table'):
            verify_public(self.doc, text)

    def test_score_table_rejects_reordering_and_extra_runs(self):
        from graphics_summary import ROOT, verify_public
        text = (ROOT/'docs/Launcher.md').read_text(encoding='utf8')
        lines = text.splitlines()
        markers = [i for i, s in enumerate(lines) if s.startswith('| Revision | Points | FPS |')]
        self.assertEqual(len(markers), 2)
        for marker in markers:
            a, b = lines[marker+2:marker+4]
            for changed in ((b, a), (a, a, b)):
                with self.subTest(header=marker, rows=len(changed)), self.assertRaisesRegex(ValueError, 'table'):
                    verify_public(self.doc, text.replace(a+'\n'+b, '\n'.join(changed), 1))

    def test_overlap_comparison_requires_the_same_backend_and_revision(self):
        for key in ('backendSha256', 'runtimeRevision'):
            original = self.rows[119][key]
            with self.subTest(key=key):
                self.rows[119][key] = self.rows[99][key]
                self.reject('mixed or missing ' + key)
                self.rows[119][key] = original

    def test_overlap_comparison_requires_complete_copies_and_counters(self):
        for ordinal, key, reason in (
                (100, 'readbackWorkerFrames', 'missing drawable or completion'),
                (103, 'deferredCommands', 'missing drawable or completion'),
                (113, 'readbackInlineFrames', 'missing drawable or completion'),
                (118, 'readbackAfterSubmitFrames', 'unexpected count of copies'),
                (119, 'distinctFrames', 'incomplete Vulkan presentation trials'),
                (120, 'gpuTimedBatches', 'incomplete Vulkan presentation trials')):
            with self.subTest(ordinal=ordinal, key=key):
                measured = self.rows[ordinal]['measured']
                measured[key] -= 1
                self.reject(reason)
                measured[key] += 1

    def test_overlap_comparison_does_not_mix_up_control_and_candidate(self):
        self.rows[117]['measured']['readbackWaitNanoseconds'] = 42
        self.reject('expected synchronous drawable readback')

    def test_combined_worker_checks_all_frames(self):
        self.rows[67]['measured']['distinctFrames'] -= 1
        self.reject('incomplete worker comparison')

    def test_partial_timing_data_is_rejected(self):
        from graphics_summary import measured
        row = self.rows[82]
        for key in ('pacing', 'longestBatchSeconds'):
            reduced = row.copy()
            del reduced[key]
            with self.subTest(missing=key), self.assertRaisesRegex(ValueError, 'missing frame timing'):
                measured(reduced)
        for value in (True, float('inf'), -1, 0):
            with self.subTest(invalid=value), self.assertRaisesRegex(ValueError, 'invalid backend duration'):
                measured(dict(row, longestBatchSeconds=value))

    def test_repeats_require_recorded_dark_pass_boundaries(self):
        from graphics_summary import measured, repeated_transitions
        scene = dict(bgraSha256='9'*64, interiorColors=1, interiorLitPixels=0,
                     variedInterior=False, submissions=3, dispatches=20, draws=1000)
        two = [scene, dict(scene, draws=234)]
        pair, = repeated_transitions(TIMING, two)
        self.assertEqual([(m['ordinal'], m['passIndex'], m['draws']) for m in pair],
                         [(1, 0, 1000), (2, 1, 234)])
        for change in (dict(interiorLitPixels=1), dict(interiorColors=2), dict(submissions=0)):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'dark pass'):
                repeated_transitions(TIMING, [scene, dict(scene, **change)])
        with self.assertRaisesRegex(ValueError, 'dark pass'):
            repeated_transitions(TIMING[:-2]+b'0\n', two)
        row = self.rows[96]
        incomplete = row.copy()
        del incomplete['repeatedTransitions']
        with self.assertRaisesRegex(ValueError, 'missing repeated'):
            measured(incomplete)
        row['repeatedTransitions'][0][1]['passIndex'] = row['repeatedTransitions'][0][0]['passIndex']
        with self.assertRaisesRegex(ValueError, 'inconsistent repeated'):
            measured(row)

    def test_pacing_must_come_from_the_same_run(self):
        from graphics_summary import add_pacing
        with self.assertRaisesRegex(ValueError, 'wrong pacing file'):
            add_pacing(self.rows[47], TIMING, {}, dict(processes=[{}]))

    def test_exact_table_entry_required_once(self):
        from graphics_repeats import lines, verify_tables
        expected = list(lines(self.doc))
        for bad in (expected[:-1], expected + [expected[0]], [s.replace('Worker', 'Other') for s in expected]):
            with self.assertRaisesRegex(ValueError, 'public runs'):
                verify_tables(self.doc, '\n'.join(bad))


class WindowComparison(unittest.TestCase):
    def setUp(self):
        import gravity_windows
        import json
        self.test = gravity_windows
        self.doc = json.loads(gravity_windows.PUBLIC.read_bytes())
        self.rows = self.doc['runs']

    def test_median_is_of_reported_values(self):
        result = self.test.summary(self.doc)
        for mode in self.test.ORDER[:3]:
            group = [r for r in self.rows if r['mode'] == mode]
            item = result['modes'][mode]
            for key in ('score', 'fps', 'firstUs', 'p99Us'):
                self.assertEqual(item[key], sorted(r[key] for r in group)[1])
        sampled = result['modes']['vulkan']
        self.assertEqual(sampled['presents'], sum(self.rows[i]['presents'] for i in (2, 4, 6)))
        self.assertGreater(result['fewerReadbacksPercent'], 98)
        for row in self.rows:
            del row['monitor']
        self.assertEqual(self.test.summary(self.doc), result)

    def test_documented_rows_match_data(self):
        rows = list(self.test.table(self.doc))
        guide = self.test.PUBLIC.with_name('Launcher.md').read_text(encoding='utf-8')
        self.assertEqual(len(rows), 9)
        self.assertEqual(guide.count('\n'.join(rows)), 1)

    def test_wrong_order_and_duplicate_evidence(self):
        self.rows[0], self.rows[1] = self.rows[1], self.rows[0]
        with self.assertRaisesRegex(ValueError, 'rotated'):
            self.test.summary(self.doc)
        self.rows[0], self.rows[1] = self.rows[1], self.rows[0]
        for key in ('timesSha256', 'executionSha256'):
            old = self.rows[3][key]
            self.rows[3][key] = self.rows[1][key]
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                self.test.summary(self.doc)
            self.rows[3][key] = old

    def test_inconsistent_measurements(self):
        row = self.rows[2]
        for key, replacement in (
            ('readbacks', row['presents']), ('score', row['score']+1), ('fps', float('nan')),
            ('benchmarkSeconds', 168.5), ('firstHostNs', 200_000_000_000),
            ('p95Us', row['maxUs']+1), ('atLeast250ms', -1), ('atLeast1s', row['intervals']),
            ('timedBatches', 1), ('monitor', dict(row['monitor'], gpuMHz=0)),
            ('monitor', dict(row['monitor'], gpuBusy=101)), ('draws', True),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.rows[2] = dict(row, **{key: replacement})
                self.test.validate(self.doc)
        self.rows[2] = row
        self.rows[0]['sourcePath'] = 'unexpected'
        with self.assertRaisesRegex(ValueError, 'fields'):
            self.test.validate(self.doc)

    def test_two_runtime_series(self):
        import json
        doc = json.loads(self.test.RUNTIMES.read_bytes())
        results = self.test.summary(doc)
        self.assertEqual(doc['guest']['previous'], self.doc['guest'])
        self.assertEqual(doc['exeSha256'], self.doc['exeSha256'])
        self.assertEqual(doc['preview'], self.doc['preview'])
        self.assertFalse({r['timesSha256'] for r in self.rows} &
                         {r['timesSha256'] for r in doc['runs']})
        guide = self.test.PUBLIC.with_name('Launcher.md').read_text(encoding='utf-8')
        self.assertEqual(guide.count('\n'.join(self.test.table(doc))), 1)
        for name in ('current', 'previous'):
            rows = [r for r in doc['runs'] if r['mode'] == name]
            mode = results['modes'][name]
            self.assertEqual(mode['score'], sorted(r['score'] for r in rows)[1])
            self.assertEqual(mode['hostMs'], round(sorted(
                r['postFirstHostNs'] / (r['presents'] - 1) for r in rows)[1] / 1e6, 3))
        previous, current, native = (results['modes'][k]['score'] for k in ('previous', 'current', 'native'))
        self.assertEqual(results['versusPreviousPercent'], round(100*(current/previous-1), 2))
        self.assertEqual(results['gapPercent'], round(100*(1-current/native), 2))

    def test_runtime_and_preview_evidence(self):
        import json
        doc = json.loads(self.test.RUNTIMES.read_bytes())
        row = doc['runs'][0]
        for key, value in (('revealAt', 2), ('firstObserved100us', row['firstObserved100us']+3000),
                           ('mode', 'vulkan'), ('readbacks', row['presents']), ('firstObserved100us', True)):
            doc['runs'][0] = dict(row, **{key: value})
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.test.validate(doc)
        doc['runs'][0] = row
        for guest in (doc['guest']['previous'], dict(doc['guest']['current'], metalManifestSha256='0'*64)):
            with self.assertRaisesRegex(ValueError, 'distinct runtimes'):
                self.test.validate(dict(doc, guest=dict(doc['guest'], current=guest)))

    def test_monitor_requires_uninterrupted_mains_power(self):
        entries = [dict(active=True, ac=1, saver=0, s=2*i, cpuBusy=7, gpuBusy=90, gpuMHz=2000,
                        tempC=67, watts=45) for i in range(84)]
        raw = dict(mode='native', code=0, samples=entries)
        self.assertEqual(self.test.telemetry(raw, 'native')['samples'], len(entries))
        for key, value in (('ac', 0), ('saver', 1), ('s', 20), ('active', False)):
            old = entries[4][key]
            entries[4][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.test.telemetry(raw, 'native')
            entries[4][key] = old


if __name__ == '__main__':
    unittest.main()
