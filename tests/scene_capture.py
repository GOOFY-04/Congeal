"""Check that benchmark scene capture rejects misleading startup evidence."""

import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from gravitymark import BENCHMARK_ARGV, HEAP, FrameCaptured, ProgressLog, SceneCapture, failed_record
from general_graphics import Evidence, command
from metal_abi import Record
from runner import parser


def state(*records):
    return dict(records=records)


def scene():
    return state(Record(op=2), Record(op=19), Record(op=21), Record(op=4),
                 Record(op=47, slot=1, a=2), Record(op=3, a=1, b=3),
                 Record(op=46), Record(op=4))


class SceneEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        row = b''.join(bytes((x % 256, x % 71, 120, 255)) for x in range(1920))
        cls.varied = row * 1080

    def setUp(self):
        self.vm = SimpleNamespace(stdout=bytearray(), encoder=SimpleNamespace(
            frame=b'previous frame', presented=317))
        self.tracker = SceneCapture(self.vm)
        self.frame = dict(width=1920, height=1080, status=4, blitStatus=4, presented=318)

    def start(self):
        self.vm.stdout.extend(b'Starting 1920x1080 Metal Benchmark\n')

    def test_general_launcher_uses_original_benchmark_arguments(self):
        for native in (False, True):
            opts = SimpleNamespace(app=Path('Demo.app'), gpu='4060', native_imports=native,
                                   backend=Path('runtime.dll') if native else None, timeout=3000, progress=30)
            cmd = command(opts, Path('run.json'))
            args = parser().parse_args(cmd[:cmd.index('--')])
            if opts.backend:
                self.assertEqual(args.backend, opts.backend.resolve())
            else:
                self.assertNotIn('--backend', cmd)
            self.assertEqual(cmd[cmd.index('--') + 1:], BENCHMARK_ARGV[1:])
            self.assertEqual((args.command, args.program, args.entry),
                             ('run', opts.app, 'MacOS/GravityMark'))
            self.assertEqual((args.gpu, args.native_imports, args.msl23), ('4060', native, True))
            self.assertTrue(args.no_libcxx)
            self.assertEqual((args.buffer_mib, args.texture_handles), (5120, 16384))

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
        obs.capture.complete(scene())
        obs.present(self.frame, self.varied[4:] + self.varied[:4])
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
