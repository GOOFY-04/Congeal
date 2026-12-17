"""Independent small-buffer controls for the private readback diagnostics."""
from collections import Counter
import hashlib
from pathlib import Path
import struct
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from geekbench_readbacks import features, compare_series  # noqa: E402
from readback_data import capture_buffers, numeric_delta, overlap, records  # noqa: E402
from readback import ReadbackCapture, LIMIT  # noqa: E402


class ReadbackChecks(unittest.TestCase):
    def test_report_matches_every_saved_value(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'capture'
            writer = ReadbackCapture(path)
            data = bytes(range(100))
            digest = hashlib.sha256(data).hexdigest()
            writer.add(digest, len(data), lambda: data)
            writer.add(digest, len(data), None)
            writer.add('d'*64, LIMIT+1, None)
            row = dict(size=len(data), sha256=digest, direction='readback')
            proc = dict(transferDigests=[row, dict(row, direction='upload')],
                        transferDigestsTruncated=False, hashedBuffers=1)
            child = dict(proc, transferDigests=[row, dict(row, size=LIMIT+1)], hashedBuffers=2)
            execution = dict(readbackCapture=writer.summary(), processes=[proc, child])
            self.assertEqual(capture_buffers(execution, path), {digest: data})
            for changed in (dict(proc, transferDigestsTruncated=True),
                            dict(proc, hashedBuffers=3),
                            dict(proc, transferDigests=[dict(row, sha256='../unsafe')])):
                with self.assertRaises(ValueError):
                    capture_buffers(dict(execution, processes=[changed, child]), path)
            invalid = dict(writer.summary(), skipped=1)
            with self.assertRaisesRegex(ValueError, 'summary'):
                capture_buffers(dict(execution, readbackCapture=invalid), path)
            file = path/(digest+'.readback')
            file.write_bytes(data[::-1])
            with self.assertRaisesRegex(ValueError, 'corrupt'):
                capture_buffers(execution, path)

    def test_permutation_keeps_duplicate_counts(self):
        raw = struct.pack('<5I', 0,1,2,1,0)
        a = records(raw, 4)
        b = records(struct.pack('<5I', 1,2,0,1,0), 4)
        c = records(struct.pack('<5I', 0,1,2,2,0), 4)
        self.assertEqual(a, b)
        self.assertEqual(overlap(a, c), dict(left=3, right=3, common=2))
        self.assertEqual(records(bytes(48), 12), Counter())
        with self.assertRaises(ValueError):
            records(raw, 12)
        result = compare_series([a]*20, [c]*19+[b])
        self.assertEqual(result['commonRange'], [2, 3])
        self.assertEqual(result['stable'], [True, False])
        self.assertEqual(result['same'], 1)

    def test_pair_resolution_checks_counts_indices_and_payload(self):
        def pack(values, index, payload=7):
            left, right = [x*24 for x in values]
            word = struct.Struct('<I').pack
            pairs = struct.pack('<3I', index, 0, payload)
            return [pairs.ljust(48000, b'\0'), word(1)] + [word(0)]*16 + [
                word(2), (left+right).ljust(96000, b'\0'), word(1), (b'c'*24).ljust(96000, b'\0')]
        reference = features(pack((b'a', b'b'), 1))
        self.assertEqual(reference, features(pack((b'b', b'a'), 0)))
        self.assertNotEqual(reference, features(pack((b'b', b'a'), 1)))
        self.assertNotEqual(reference, features(pack((b'a', b'b'), 1, 8)))
        for pos in (1, 18, 20):
            bad = pack((b'a', b'b'), 1)
            bad[pos] = bytes(4)
            with self.assertRaisesRegex(ValueError, 'padding'):
                features(bad)
        with self.assertRaisesRegex(ValueError, 'bounds'):
            features(pack((b'a', b'b'), 2))

    def test_float_diagnostics_preserve_strict_differences(self):
        a = struct.pack('<9I', 0, 0x7f800000, 0xffc00000, 1, 0xbf800000, 4, 13, 33, 0x3f800000)
        b = struct.pack('<9I', 0x80000000, 0x7f800000, 0xffc00001, 0x80000001, 0xbf800001, 0, 0, 0, 0)
        result = numeric_delta(a, b)
        self.assertEqual(result['nonfinitePairs'], 2)
        self.assertEqual(result['signedZeroChanges'], 1)
        self.assertEqual(result['wordsWithDifferentBits'], 8)
        self.assertEqual(list(result['ulp'].values()), [1,1,2,1,1,1])
        self.assertEqual(result['maxAbsolute'], 1)
        self.assertEqual(result['maxRelative'], 2)
        self.assertIsNone(numeric_delta(a[4:8], b[4:8])['maxAbsolute'])
        with self.assertRaises(ValueError):
            numeric_delta(a, b[:-1])


if __name__ == '__main__':
    unittest.main()
