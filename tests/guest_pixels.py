"""Check the optional readback observer against the original Pillow computation."""
import random
import unittest

from gravitymark import Image
from pixel_stats import BgraStats


class PixelStatistics(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.native = BgraStats()

    def compare(self, raw, w, h, box=None):
        box = box or (0, 0, w, h)
        area = Image.frombytes('RGBA', (w, h), raw, 'raw', 'BGRA').crop(box).convert('RGB')
        expected = len(area.getcolors(4096) or ()) or 4097, sum(area.convert('L').histogram()[4:])
        self.assertEqual(self.native(raw, (w, h), box), expected)
        return expected

    def test_dark_transitions_and_alpha(self):
        # The threshold is only reachable with R <= 11, G <= 5, B <= 30.
        # Compare every near-black transition independently.
        pixels = []
        for red in range(13):
            for green in range(8):
                for blue in range(33):
                    p = bytes((blue, green, red, (red*green+blue) & 255))
                    self.compare(p, 1, 1)
                    pixels.append(p)
        self.compare(b''.join(pixels), 33, 13*8)
        self.assertEqual(self.compare(b''.join(bytes((32, 16, 88, a)) for a in range(256)), 16, 16),
                         (1, 256))

    def test_color_limit_crop_and_extents(self):
        rng = random.Random(145)
        for n in (1, 63, 64, 4095, 4096, 4097, 8192):
            raw = b''.join(i.to_bytes(4, 'little') for i in range(n))
            self.assertEqual(self.compare(raw*7, n, 7)[0], min(n, 4097))
        self.compare(rng.randbytes(1920*1080*4), 1920, 1080, (240, 135, 1680, 945))
        self.compare(rng.randbytes(137*75*4), 137, 75, (3, 1, 136, 70))
        self.compare(bytes((3, 3, 3, 255))*4000 + bytes((4, 4, 4, 255))*4000, 80, 100)
        for size, bounds in (((1, 2), (0, 0, 1, 1)), ((1, 1), (0, 0, 0, 1)),
                             ((1, 1), (-1, 0, 1, 1)), ((1, 1), (0, 0, 2, 1)),
                             ((2**32+1, 1), (0, 0, 1, 1))):
            with self.assertRaises(ValueError):
                self.native(bytes(4), size, bounds)
        with self.assertRaises(TypeError):
            self.native(bytearray(4), (1, 1), (0, 0, 1, 1))


if __name__ == '__main__':
    unittest.main()
