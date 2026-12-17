"""Synthetic parser tests. These fixtures are never input to the benchmark runner."""

import unittest

from gravitymark_result import frame_times, result_from_log, result_lines, scene_work, verified_metrics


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


if __name__ == '__main__':
    unittest.main()
