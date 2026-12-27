"""Synthetic parser tests. These fixtures are never input to the benchmark runner."""

import unittest

from gravitymark_result import frame_pacing, frame_times, result_from_log, result_lines, scene_work, verified_metrics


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


if __name__ == '__main__':
    unittest.main()
