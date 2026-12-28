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
from geekbench_readbacks import features, features712, compare_series  # noqa: E402
from horizon_readbacks import partition, submission  # noqa: E402
from readback_data import capture_buffers, numeric_delta, overlap, permutation_span, records  # noqa: E402
from readback import ReadbackCapture, LIMIT  # noqa: E402


class ReadbackChecks(unittest.TestCase):
    def test_longest_balanced_prefix(self):
        # Compare to a quadratic reference on duplicate-rich inputs, including
        # all-zero rows, a second match after a mismatch and partial lookahead.
        from random import Random
        rng = Random(940)
        for width in (1, 4, 8, 20, 24, 32, 64):
            for _ in range(30):
                x = [rng.randrange(5) for _ in range(23)]
                y = x[:]
                rng.shuffle(y)
                y[-1] = (x[-1]+1) % 5
                y[7:10] = x[4:7]
                encode = lambda rows: b''.join(i.to_bytes(width, 'little') for i in rows) + b'abc'
                last = 22*width
                longest = max(i for i in range(24) if Counter(x[:i]) == Counter(y[:i]))
                self.assertEqual(permutation_span(encode(x), encode(y), width, last),
                                 (longest, sum((Counter(x)-Counter(y)).values())))
        self.assertEqual(permutation_span(b'abbac', b'baabc', 1, 3), (4, 0))
        self.assertEqual(permutation_span(b'aabbc', b'abbbc', 1, 1), (1, 1))

    def test_incomplete_balanced_prefix(self):
        for width, last in ((True, 1), (0, 1), (65, 1), (1, True), (1, -1), (1, 3),
                            (1, 1), (1, 2), (2, 1)):
            with self.assertRaises(ValueError):
                permutation_span(b'abc', b'bbc', width, last)
        with self.assertRaises(ValueError):
            permutation_span(b'ab', b'aa', 4, 1)
        with self.assertRaises(ValueError):
            permutation_span(b'aba', b'bbb', 1, 0)
        with self.assertRaises(ValueError):
            permutation_span(b'aa', b'b', 1, 0)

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

    def test_counted_prefix_includes_empty_records_and_duplicates(self):
        word = struct.Struct('<I').pack
        aa, bb, zero = b'a' * 12, b'b' * 12, bytes(12)
        a, count, h1, t1 = partition(word(3), aa + zero + aa + bb + zero)
        b, other, h2, t2 = partition(word(3), aa + aa + zero + bb + zero)
        self.assertEqual(a, Counter({aa: 2, zero: 1}))
        self.assertEqual((a, count, other, t1), (b, 1, 1, t2))
        self.assertNotEqual(h1, h2)
        self.assertEqual(partition(word(0), aa)[0:2], (Counter(), 1))
        self.assertEqual(partition(word(1), aa)[0:2], (Counter({aa: 1}), 0))
        for invalid, table in ((word(2), aa), (word(1), aa[:-1]), (word(0), b''), (bytes(2), aa)):
            with self.assertRaises(ValueError):
                partition(invalid, table)

    def test_count_and_table_require_adjacent_submissions_and_verified_grid(self):
        count = dict(submission=5, dispatches=10, offset=0, size=4, direction='readback')
        table = dict(count, submission=6, size=3457440)
        grid = [9, 19, 1, 1, 1, 2, 1, 1]
        last = [1, 19, 5, 3, 1, 8, 4, 1]
        launch = dict(submission=4, count=10, gridRuns=[grid, last],
                      indirectGridDispatches=0, directInvocations=498)
        for key, fmt, first, second in (
                ('grid', '<I6Q', grid[1:], last[1:]), ('extent', '<I3Q', grid[1:5], last[1:5]),
                ('group', '<3Q', grid[5:], last[5:]), ('threads', '<3Q', [2, 1, 1], [40, 12, 1])):
            raw = struct.pack(fmt, *first)*9 + struct.pack(fmt, *second)
            launch[key + 'Sha256'] = hashlib.sha256(raw).hexdigest()
        self.assertEqual(submission(table, count, launch), last[2:])
        for changed in (dict(count, direction='upload'), dict(count, dispatches=9), dict(count, offset=4),
                        dict(count, submission=3), dict(count, size=8)):
            with self.assertRaises(ValueError):
                submission(table, changed, launch)
        with self.assertRaises(ValueError):
            submission(table, count, dict(launch, gridSha256='0'*64))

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

    def test_coupled_descriptors_preserve_feature_associations(self):
        from feature_prefixes import coupled
        features = b'a'*24 + b'b'*24
        data = b'x'*32 + b'y'*32
        self.assertEqual(coupled(features, data, 2), coupled(features[::-1], data[::-1], 2))
        self.assertNotEqual(coupled(features, data, 2), coupled(features, data[::-1], 2))
        self.assertEqual(len(coupled(bytes(48), bytes(64), 2)), 1)
        self.assertEqual(sum(coupled(bytes(48), bytes(64), 2).values()), 2)
        for short in (data[:-1], b''):
            with self.assertRaises(ValueError):
                coupled(features, short, 2)

    def test_ranked_candidate_checks(self):
        from feature_prefixes import top_candidates, counted
        coords = [bytes([i])*8 for i in range(4)]
        def item(i, rank):
            return coords[i]+struct.pack('<f', rank)+b'a'*12

        candidates = [item(3, 1), item(2, -1), item(0, 3)]
        self.assertEqual(top_candidates(coords, candidates, 2), Counter([item(0, 3), item(3, 1)]))
        for bad in [item(1, float('nan')), item(1, float('inf')), item(1, 1), item(0, 2),
                    b'?'*24, candidates[0][:-1]]:
            with self.assertRaises(ValueError):
                top_candidates(coords, candidates+[bad], 2)
        for k in (0, 3, -2):
            with self.assertRaises(ValueError):
                top_candidates(coords, candidates, k)
        digest = hashlib.sha256(struct.pack('<I', 3)).hexdigest()
        buf = dict(bytes=4, originalSha256=digest, replaySha256=digest)
        self.assertTrue(counted(buf, 3))
        self.assertFalse(counted(buf, 2))
        self.assertFalse(counted(dict(buf, bytes=8), 3))
        self.assertFalse(counted(dict(buf, replaySha256='0'*64), 3))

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

    def test_dense_feature_rows_verify_both_indices_sentinel_and_tail(self):
        word = struct.Struct('<I').pack

        def pack(left=b'ab', right=b'cd', target=0, payload=7, missing=0, first=0):
            i = left.index(b'a')
            rows = [(0xffffffff, missing)] * 2
            rows[i] = (target, payload)
            matches = b''.join(struct.pack('<III', k if k else first, *row) for k, row in enumerate(rows))
            return [word(2), (left[:1]*20 + left[1:]*20).ljust(80000, b'\0'),
                    word(2), (right[:1]*20 + right[1:]*20).ljust(80000, b'\0'),
                    matches.ljust(48000, b'\0')]

        ref = features712(pack())
        self.assertEqual(ref, features712(pack(b'ba', b'dc', 1)))
        self.assertEqual(ref[3], Counter({b'b'*20: 1}))
        self.assertNotEqual(ref, features712(pack(target=1)))
        self.assertNotEqual(ref, features712(pack(payload=9)))
        self.assertEqual(features712(pack(b'a\0'))[3], Counter({bytes(20): 1}))
        for data in (pack(target=2), pack(first=1), pack(missing=1), pack()[:-1]):
            with self.assertRaises(ValueError):
                features712(data)
        for pos in range(5):
            data = pack()
            data[pos] = word(4001) if pos in (0, 2) else data[pos][:-1]+b'x'
            with self.assertRaises(ValueError):
                features712(data)

    def test_particle_groups_use_complete_inputs_and_count_real_mismatches(self):
        from particle_readbacks import summarize

        def run(width, code, last):
            cold = (('grid', (width,)), ('constants', ('initial',)))
            hot = (('grid', (width,)), ('constants', (code,)))
            return width, (cold,) + (hot,)*19, ('one',)*19 + (last,)

        a, b = run(64, 'x', 'one'), run(64, 'x', 'two')
        result = summarize({1: a, 2: b, 3: run(64, 'y', 'one'), 4: run(128, 'x', 'two')})
        self.assertEqual([r['runs'] for r in result['groups']], [[1, 2], [3], [4]])
        self.assertEqual(result['changedFields'], ['constants', 'grid'])
        self.assertEqual(result['groups'][0]['distinctOutputs'], 2)
        self.assertEqual((result['equalInputMatches'], result['equalInputComparisons']), (19, 20))
        with self.assertRaises(ValueError):
            summarize({1: a, 2: (128, b[1], b[2])})
        with self.assertRaises(ValueError):
            summarize({1: a, 2: (64, b[1], b[2][:-1])})

    def test_particle_grid_hypothesis_checks_every_digest(self):
        from particle_readbacks import launch_width

        def digest(fmt, *args):
            return hashlib.sha256(struct.pack('<'+fmt, *args)*1000).hexdigest()
        dims = (4096, 1, 1, 64, 1, 1)
        row = dict(count=1000, directInvocations=1000*4096*64, gridRuns=None,
                   unknownFunctions=0, indirectGridDispatches=0,
                   gridSha256=digest('I6Q', 19, *dims), extentSha256=digest('I3Q', 19, *dims[:3]),
                   groupSha256=digest('3Q', *dims[3:]), threadsSha256=digest('3Q', 4096*64, 1, 1))
        self.assertEqual(launch_width(row), 64)
        row['gridRuns'] = [[1000, 19, *dims]]
        self.assertEqual(launch_width(row), 64)
        for key in ('extentSha256', 'threadsSha256', 'groupSha256', 'gridSha256'):
            with self.assertRaises(ValueError):
                launch_width(dict(row, **{key: 'e'*64}))
        for bad in (dict(unknownFunctions=1), dict(gridRuns=[[1000, 18, *dims]]),
                    dict(directInvocations=1000*4096*128)):
            with self.assertRaises(ValueError):
                launch_width({**row, **bad})

    def test_particle_grids_are_release_specific(self):
        from particle_readbacks import launch_width

        def digest(fmt, *args):
            return hashlib.sha256(struct.pack('<'+fmt, *args)*200).hexdigest()
        dims = (4096, 1, 1, 256, 1, 1)
        row = dict(count=200, directInvocations=200*4096*256, gridRuns=[[200, 19, *dims]],
                   unknownFunctions=0, indirectGridDispatches=0,
                   gridSha256=digest('I6Q', 19, *dims), extentSha256=digest('I3Q', 19, *dims[:3]),
                   groupSha256=digest('3Q', *dims[3:]), threadsSha256=digest('3Q', 4096*256, 1, 1))
        self.assertEqual(launch_width(row, '6.7.1'), 256)
        self.assertEqual(launch_width(dict(row, gridRuns=None), '6.7.1'), 256)
        for version in ('7.1.2', 'unknown'):
            with self.assertRaises(ValueError):
                launch_width(row, version)
        for change in (dict(count=1000), dict(threadsSha256='f'*64), dict(indirectGridDispatches=1)):
            with self.assertRaises(ValueError):
                launch_width({**row, **change}, '6.7.1')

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
