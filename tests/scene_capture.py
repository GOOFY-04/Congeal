"""Check that benchmark scene capture rejects misleading startup evidence."""

import unittest
from types import SimpleNamespace
from gravitymark import FrameCaptured, SceneCapture, failed_record
from metal_abi import Record


def state(*records):
    return dict(records=records)


def scene():
    return state(Record(op=2), Record(op=19), Record(op=21), Record(op=4),
                 Record(op=47, slot=1, a=2), Record(op=3, a=1, b=3),
                 Record(op=46), Record(op=4))


class SceneEvidence(unittest.TestCase):
    def setUp(self):
        self.vm = SimpleNamespace(stdout=bytearray(), encoder=SimpleNamespace(
            frame=b'previous frame', presented=317))
        self.tracker = SceneCapture(self.vm)
        self.frame = dict(width=1920, height=1080, status=4, blitStatus=4, presented=318)

    def start(self):
        self.vm.stdout.extend(b'Starting 1920x1080 Metal Benchmark\n')

    def test_initialization(self):
        self.tracker.complete(scene())
        self.tracker.present(self.frame, b'loading')
        self.assertEqual(self.tracker.candidates, [])
        self.start()
        self.tracker.complete(state(Record(op=3, a=1, b=3), Record(op=38)))
        self.tracker.present(self.frame, b'another nonuniform loading frame')
        self.assertEqual(self.tracker.candidates[-1]['mrtDraws'], 0)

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
        self.tracker.complete(scene())
        self.tracker.present(self.frame, self.vm.encoder.frame)
        for key, value in [('width', 1280), ('height', 720), ('status', 5), ('blitStatus', 5)]:
            self.tracker.complete(scene())
            self.tracker.present({**self.frame, key: value}, b'new')
        self.assertEqual(len(self.tracker.candidates), 5)

    def test_preceding_presentation_cannot_supply_compute(self):
        self.start()
        self.tracker.complete(state(Record(op=2), Record(op=19), Record(op=4)))
        self.tracker.present(self.frame, b'one')
        self.tracker.complete(state(*scene()['records'][4:]))
        self.tracker.present(self.frame, b'two')
        self.assertEqual(self.tracker.candidates[-1]['dispatches'], 0)

    def test_scene_across_multiple_submissions(self):
        self.start()
        commands = scene()['records']
        self.tracker.complete(state(*commands[:4]))
        self.tracker.complete(state(*commands[4:]))
        with self.assertRaises(FrameCaptured):
            self.tracker.present(self.frame, b'scene')
        proof = self.tracker.candidates[-1]
        self.assertEqual(proof['submissions'], 2)
        self.assertEqual(proof['dispatches'], 1)
        self.assertEqual(proof['computeBarriers'], 1)
        self.assertEqual(proof['indirectDraws'], 1)
        self.assertEqual(proof['mrtDraws'], 1)
        self.assertEqual(proof['maxColors'], 2)


if __name__ == '__main__':
    unittest.main()
