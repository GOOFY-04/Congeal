"""Check the overlay exclusion and highlight measurements on encoded RGB frames."""
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from gravity_image import compare, load_rgb, regions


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
