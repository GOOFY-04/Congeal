"""Check the overlay exclusion and highlight measurements on encoded RGB frames."""
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gravity_image import compare, load_rgb, regions  # noqa: E402


class BenchmarkImages(unittest.TestCase):
    def test_motion_matching_independent_of_brightness_and_overlay(self):
        from gravity_motion import features
        a = np.zeros((1080, 1920, 3), dtype=np.float32)
        a[500:] = 100
        b = a * 1.5 + 20
        b[:72] = b[:, :96] = 255
        self.assertAlmostEqual(float(features(a) @ features(b)), 1, places=6)
        self.assertAlmostEqual(float(features(a) @ features(100-a)), -1, places=6)
        self.assertFalse(features(np.zeros_like(a)).any())

    def test_overlay_is_excluded_and_unsigned_subtraction_is_signed(self):
        base = np.zeros((1080, 1920, 3), np.uint8)
        base[300:600, :, :] = 255
        changed = base.copy()
        changed[~regions()['scene']] = 127
        changed[300:600, :650, :] = 0
        result = compare(base, changed)
        self.assertEqual(result['sky']['rgbMAE'], 0)
        self.assertEqual(result['belt']['meanAbsoluteDelta'], 0)
        self.assertLess(result['planet']['meanDelta'], -175)
        self.assertGreater(result['planet']['reference']['white'], .8)
        self.assertEqual(result['planet']['reference']['channelClipping'][0],
                         result['planet']['reference']['white'])
        self.assertLess(result['planet']['candidate']['nearWhite'], .15)
        self.assertEqual(result['structure']['blocks'], 922)
        self.assertGreater(result['structure']['correlation'], 0)

    def test_saturated_channel_can_have_low_luma(self):
        a = np.zeros((1080, 1920, 3), np.uint8)
        b = a.copy()
        b[:, :, 0] = 255
        result = compare(a, b)
        self.assertEqual(result['scene']['candidate']['channelClipping'], [1, 0, 0])
        self.assertEqual(result['scene']['candidate']['nearWhite'], 0)
        self.assertEqual(result['scene']['rgbMAE'], 85)
        self.assertEqual(result['structure']['correlation'], 0)
        with self.assertRaises(ValueError):
            compare(a[:800], b)

    def test_surface_filter_and_asymmetric_borders(self):
        from gravity_present import expected
        # 2:1 into 6:6 occupies rows 1..3. The extra odd pixel goes below.
        rgb = np.array([[[0, 0, 0], [255, 255, 255]]], dtype=np.uint8)
        self.assertTrue(np.array_equal(expected(rgb, (2, 1)), rgb))
        out = expected(rgb, (6, 6))
        self.assertEqual(out.shape, (6, 6, 3))
        self.assertFalse(out[0].any() or out[4:].any())
        self.assertEqual(out[2, :, 0].tolist(), [0, 0, 85, 170, 255, 255])
        vertical = expected(rgb.transpose(1, 0, 2), (6, 6))
        self.assertTrue(np.array_equal(vertical, out.transpose(1, 0, 2)))
        self.assertEqual(expected(rgb, (1, 1))[0, 0, 0], 128)
        self.assertEqual(expected(rgb, (1, 1), True)[0, 0, 0], 188)
        with self.assertRaises(ValueError):
            expected(rgb, (999999, 1))

    def test_surface_color_errors_are_signed_and_include_edges(self):
        from gravity_present import compare
        a = np.zeros((16, 32, 3), dtype=np.uint8)
        a[:, :, 0] = 191
        b = a.copy()
        b[0, 0, 0] = 10
        b[0, 0, 1] = 1
        d = compare(a, b, False)
        self.assertEqual(d['samples'], 16*32*3)
        self.assertEqual(d['maxDelta'], 181)
        self.assertEqual(d['overOne'], 1)
        self.assertEqual(d['signedMean'], -180/(16*32*3))
        self.assertEqual(d['mae'], 182/(16*32*3))
        self.assertEqual(d['reference'], d['measured'])

    def test_bgra8_envelope_rejects_bias_spikes_and_wrong_format(self):
        from gravity_present import check_bgra8
        entry = dict(pixelFormat=80, scene=3, maxDelta=2, mae=.045,
                     measured=dict(nearWhite=.00006), reference=dict(nearWhite=.00012))
        check_bgra8([entry])
        for change in (dict(maxDelta=3), dict(mae=.051), dict(pixelFormat=81),
                       dict(measured=dict(nearWhite=0.)), dict(measured=dict(nearWhite=.001))):
            with self.assertRaises(ValueError):
                check_bgra8([entry, dict(entry, **change)])
        with self.assertRaises(ValueError):
            check_bgra8([])

    def test_layer_frame_zero_matches_first_drawable(self):
        import hashlib
        import json
        from gravity_present import verify
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            shots = base/'captures'
            shots.mkdir()
            color = (227, 110, 20)
            png = Image.new('RGBA', (1920, 1080), (*color, 255))
            png.save(shots/'scene-1.png')
            frame = dict(swapchain=dict(width=32, height=18, frame=1), pixelFormat=80,
                         readback=True, bgraSha256=hashlib.sha256(png.tobytes('raw', 'BGRA')).hexdigest())
            data = dict(status='benchmark-finished', inputUnchanged=True, exitCode=0, windowFrames=1,
                        scenePresentations=[frame], capturedScenes=[1])
            report = base/'summary.json'
            report.write_text(json.dumps(data), encoding='utf8')
            Image.new('RGB', (32, 18), color).save(base/'0.ppm')
            self.assertEqual(verify(base, base)[0]['maxDelta'], 0)
            frame['bgraSha256'] = '0'*64
            report.write_text(json.dumps(data), encoding='utf8')
            with self.assertRaisesRegex(ValueError, 'drawable changed'):
                verify(base, base)
            (base/'0.ppm').rename(base/'1.ppm')
            with self.assertRaisesRegex(ValueError, 'screenshots'):
                verify(base, base)

    def test_strict_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'reference.png'
            for size, mode in [((100, 100), 'RGB'), ((1920, 1080), 'L')]:
                Image.new(mode, size).save(path)
                with self.assertRaises(ValueError):
                    load_rgb(path)
            Image.new('RGBA', (1920, 1080), (11, 22, 33, 0)).save(path)
            self.assertEqual(load_rgb(path)[0, 0].tolist(), [11, 22, 33])


if __name__ == '__main__':
    unittest.main()
