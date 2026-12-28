"""CPU-only checks for the compute replay and its independent report verifier."""
import ctypes as ct
import hashlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tests'), str(ROOT/'pebble-lab/darwin'), str(ROOT/'tools')]
from compute_replay import (CHUNK, DEFAULT_MIB, Replay, Selection, bounds, budget, resources, selectors,  # noqa: E402
                            substitute)
from compute_replay import MAX_RECORD_WINDOW, permutations  # noqa: E402
from geekbench_replay import pair  # noqa: E402
from readback import ReadbackCapture  # noqa: E402
from readback_data import replay_buffers  # noqa: E402
from verify_replay import verify_replays  # noqa: E402


class FakeRecord(ct.Structure):
    _fields_ = [('op', ct.c_uint32), ('a', ct.c_void_p), ('b', ct.c_void_p), ('offset', ct.c_uint64)]


class ReplayChecks(unittest.TestCase):
    def test_selectors(self):
        key = 'a'*64
        self.assertEqual(selectors(['2', key.upper()], 2), [2, key])
        for values, matches in ((['2', '2'], 1), (['0'], 1), ([key, key.upper()], 2), ([], 2),
                                (['9']*17, 1), (['a'*63], 1), (['1'], True), (['3'], 21),
                                (['0x123'], 1), ([str(n)*64 for n in range(4)], 20)):
            with self.assertRaises(ValueError):
                selectors(values, matches)
        selection = Selection([2, key], 2)
        self.assertIsNone(selection.select(1, None))
        for n, wanted in ((2, [2, key]), (3, [key])):
            self.assertEqual(selection.select(n, dict(functionSha256=key))['selectors'], wanted)
        self.assertIsNone(selection.select(4, dict(functionSha256=key)))

    def test_preserve_aliases_and_offsets(self):
        records = [FakeRecord(5, 11, 10, 4), FakeRecord(11, 15), FakeRecord(12, 10, None, 128),
                   FakeRecord(12, 10), FakeRecord(12), FakeRecord(6, 10), FakeRecord(20, 10)]
        api = SimpleNamespace(buffers={1: dict(handle=10, size=1024, staging=11)}, placements={})
        vm = SimpleNamespace(metal_abi=api, handle=lambda *a: dict(length=144, storageMode=1))
        why, found = resources(vm, records)
        self.assertIsNone(why)
        self.assertEqual([(b.handle, b.kind) for b in found], [(11, 'staging'), (10, 'managed')])
        copies = [substitute(r, {10: 21, 11: 22}) for r in records]
        self.assertEqual([r.a for r in copies], [22, 15, 21, 21, None, 21, 21])
        self.assertEqual((copies[0].b, records[0].b, copies[2].offset), (21, 10, 128))
        self.assertEqual(records[2].a, 10)
        for op in (3, 15, 16, 39, 41, 48, 999):
            self.assertEqual(resources(vm, records+[FakeRecord(op)])[0], 'unsupported-op')
        self.assertEqual(resources(vm, [FakeRecord(4)])[0], 'no-dispatch')
        self.assertEqual(resources(vm, [FakeRecord(19)])[0], 'no-buffers')
        self.assertEqual(resources(vm, [FakeRecord(20, 70)])[0], 'unknown-buffer')
        api.buffers[1]['size'] = budget(DEFAULT_MIB)
        self.assertEqual(resources(vm, records)[0], 'byte-limit')
        self.assertIsNone(resources(vm, records, budget(1024))[0])
        api.buffers[1]['size'] += 4
        self.assertEqual(resources(vm, records, budget(1024))[0], 'byte-limit')
        api.placements[1] = 1
        self.assertEqual(resources(vm, records)[0], 'heap-alias')

    def test_budget(self):
        data, _, row, _ = self.report()
        self.assertEqual(Selection([1], 1).limit, 512 << 20)
        row['allocationBytes'] = (512 << 20) + 4
        with self.assertRaises(ValueError):
            verify_replays(data)
        data['computeReplay']['budgetMiB'] = 1024
        verify_replays(data, strict=True)
        for value in (1, 512, 1025, 0, -1, '1024', None, True, 1024.):
            data['computeReplay']['budgetMiB'] = value
            with self.assertRaises(ValueError):
                verify_replays(data)
        for value in (1025, 0, -1, True):
            with self.assertRaises(ValueError):
                Selection([1], 1, mib=value)

    def test_range(self):
        for n in range(1, 19):
            for a in range(n):
                for b in range(a, n):
                    right = bytearray(n)
                    right[a] = right[b] = 1
                    self.assertEqual(bounds(bytes(n), bytes(right), CHUNK), (CHUNK+a, CHUNK+b))

    @staticmethod
    def report():
        key = 'd'*64
        config = dict(selectors=[3, key], matches=1)
        buf = dict(storage='managed', bytes=16, inputSha256='1'*64, originalSha256='0'*64, replaySha256='0'*64)
        row = dict(submission=3, selectors=[3, key], status='identical', differingBuffers=0,
                   buffers=[buf], allocationBytes=1024, computeBatches=1, copyBatches=3, diagnosticSeconds=1.)
        proc = dict(submissions=5, dispatchDigests=[dict(submission=i, functionSha256=key, count=3)
                                                   for i in (3, 4)], dispatchDigestsTruncated=False,
                    computeReplays=[row])
        return dict(computeReplay=config, processes=[proc]), proc, row, buf

    def test_replay_prefix_window(self):
        from readback_data import replay_prefixes
        for size, change in ((16, 12), (4 << 20 | 4, 17), (MAX_RECORD_WINDOW + 99, MAX_RECORD_WINDOW-1),
                             (MAX_RECORD_WINDOW + 99, MAX_RECORD_WINDOW)):
            with self.subTest(size=size, change=change), tempfile.TemporaryDirectory() as d:
                data, _, row, buf = self.report()
                path = Path(d)/'pairs'
                data['computeReplay'].update(compareRecords=True, budgetMiB=512)
                left = bytes(size)
                right = left[:change]+b'x'+left[change+1:]
                probe = Replay.__new__(Replay)
                probe.records = True
                probe.capture, probe.prefixes = None, ReadbackCapture(path)
                probe.chunk = (size+3) & -4
                payload = ct.create_string_buffer(left.ljust(probe.chunk, b'\0')+right)
                probe.address = ct.addressof(payload)
                probe.staging = 10
                probe.mapping = {7: 12}
                probe._submit = lambda *a, **k: None
                obj = SimpleNamespace(size=size, allocation=probe.chunk, handle=7)
                with unittest.mock.patch('compute_replay.copy_record', return_value=None):
                    a, b, first, last = probe._compare(obj, output=buf)
                self.assertEqual((first, last), (change, change))
                buf.update(bytes=size, originalSha256=a, replaySha256=b, firstDifference=first, lastDifference=last)
                row.update(allocationBytes=probe.chunk, status='different', differingBuffers=1)
                data['replayPrefixCapture'] = probe.prefixes.summary()
                verify_replays(data)
                with self.assertRaises(ValueError):
                    verify_replays(data, strict=True)
                samples = replay_prefixes(data, path)
                if last >= MAX_RECORD_WINDOW:
                    self.assertEqual(samples, {})
                    self.assertNotIn('replayPrefixSha256', buf)
                    continue
                n = min(size, change+64)
                self.assertEqual(sorted(samples.values()), [left[:n], right[:n]])
                with self.assertRaises(ValueError):
                    verify_replays({k: v for k, v in data.items() if k != 'replayPrefixCapture'})
                with self.assertRaises(ValueError):
                    verify_replays(dict(data, replayPrefixCapture=dict(data['replayPrefixCapture'], files=0)))
                buf['firstDifference'] -= 1
                with self.assertRaises(ValueError):
                    replay_prefixes(data, path)
                buf['firstDifference'] += 1
                (path/(buf['replayPrefixSha256']+'.readback')).write_bytes(bytes(n))
                with self.assertRaises(ValueError):
                    replay_prefixes(data, path)

    def test_changed_record_window(self):
        import random
        from readback import WIDTHS
        rng = random.Random(129)
        for n in (12, 16, 128, 240, 448, 960, 3648):
            for width in WIDTHS:
                if n % width or n < width*2:
                    continue
                records = [rng.randbytes(width) for _ in range(n//width)]
                left = b''.join(records)
                rng.shuffle(records)
                right = b''.join(records)
                if left == right:
                    continue
                expected = [w for w in WIDTHS if not n % w and
                            sorted(left[i:i+w] for i in range(0, n, w)) ==
                            sorted(right[i:i+w] for i in range(0, n, w))]
                self.assertEqual(permutations(left, right, n, *bounds(left, right, 0)), expected)
        # The last changed record extends beyond the scan limit.
        n = MAX_RECORD_WINDOW + max(WIDTHS)-1
        start = MAX_RECORD_WINDOW // 12 * 12
        right = bytes(start) + b'x' + bytes(n-start-1)
        left = bytes(start-12) + b'x' + bytes(n-start+11)
        self.assertIn(12, permutations(left, right, 12 << 20, start-12, start))
        self.assertIsNone(permutations(left, right, 12 << 20, 0, MAX_RECORD_WINDOW))
        self.assertEqual(permutations(bytes(24), b'a'+bytes(23), 24, 0, 0), [])

    def test_record_report_keeps_raw_mismatch(self):
        data, _, row, buf = self.report()
        data['computeReplay'].update(budgetMiB=512, compareRecords=True)
        row.update(status='different', differingBuffers=1)
        buf.update(replaySha256='b'*64, firstDifference=3, lastDifference=11, permutationWidths=[4, 8])
        verify_replays(data)
        with self.assertRaises(ValueError):
            verify_replays(data, strict=True)
        for bad in ([8, 4], [4, 4], [False], [12], [16], None, [8.]):
            buf['permutationWidths'] = bad
            with self.assertRaises(ValueError):
                verify_replays(data)
        buf['permutationWidths'] = []
        data['computeReplay']['compareRecords'] = False
        with self.assertRaises(ValueError):
            verify_replays(data)

    def test_bounded_permutation_aggregates(self):
        from geekbench_replay import record_groups
        from replay_summary import check_records
        same = dict(bytes=64)
        small = dict(bytes=96000, firstDifference=4, permutationWidths=[4, 8, 24])
        different = dict(small, permutationWidths=[])
        huge = dict(bytes=8 << 20, firstDifference=3 << 20, permutationWidths=None)
        groups = record_groups([dict(buffers=[small, different, same]), dict(buffers=[huge, small])])
        self.assertEqual(groups, [dict(bytes=96000, buffers=1, widths=[]),
                                  dict(bytes=96000, buffers=2, widths=[4, 8, 24]),
                                  dict(bytes=8 << 20, buffers=1, widths=None)])
        check_records(groups, 4, 1, 8 << 20)
        for bad in (groups[::-1], groups[:2], groups + [groups[-1]], [dict(groups[0], private=True), *groups[1:]],
                    [groups[0], dict(groups[1], widths=None), groups[2]],
                    [groups[0], dict(groups[1], widths=[8, 4]), groups[2]],
                    [groups[0], dict(groups[1], widths=[28]), groups[2]],
                    [groups[0], dict(groups[1], widths=[True]), groups[2]]):
            with self.assertRaises(ValueError):
                check_records(bad, 4, 1, 8 << 20)
        for changed, large, budget in ((3, 1, 8), (4, 2, 8), (4, 1, 4)):
            with self.assertRaises(ValueError):
                check_records(groups, changed, large, budget << 20)

    def test_replay_aggregate(self):
        import copy
        from replay_summary import check_public, validate, HORIZON, FEATURES, PARTICLES
        doc = check_public()
        for row in doc['runs']:
            validate(row)
            for field, value in [('strictIdentical', True), ('score', 10), ('exitCode', 0),
                                 ('guestReadbacks', 0), ('reportSha256', 'x'), ('extra', 'private')]:
                with self.assertRaises(ValueError):
                    validate(dict(row, **{field: value}))
            for name, field, value in [(HORIZON, 'finalDimensions', [108, 11, 1, 128, 16, 1]),
                                       (HORIZON, 'candidateLayout', {}), (FEATURES, 'oversizedDifferences', 500),
                                       (FEATURES, 'peakAllocationBytes', (1 << 30)+4), (FEATURES, 'buffers', -1),
                                       (PARTICLES, 'identicalBuffers', 79), (PARTICLES, 'identicalReadbacks', 19),
                                       (PARTICLES, 'identicalReplays', True)]:
                changed = copy.deepcopy(row)
                changed['checks'][name][field] = value
                with self.assertRaises(ValueError):
                    validate(changed)

    def test_671_storage_inheritance_must_be_unused(self):
        from replay_summary import check_public, validate
        old, modern = check_public()['runs'][:2]
        active = dict(old, inheritLinearStorage=True, linearTextures=0)
        validate(active)
        for bad in (dict(old, inheritLinearStorage=True), dict(active, linearTextures=True),
                    dict(active, linearTextures=1), dict(active, linearStorageOverrides=1),
                    dict(active, inheritLinearStorage=False), dict(modern, inheritLinearStorage=False),
                    dict(modern, linearTextures=0), dict(modern, linearStorageOverrides=0)):
            with self.assertRaises(ValueError):
                validate(bad)

    def test_diagnostic_tables_do_not_mask_duplicate_or_missing_rows(self):
        from replay_summary import ROOT, check_public, verify_public, group_lines, lines
        doc = check_public()
        md = (ROOT/'docs/Launcher.md').read_text(encoding='utf8')
        for line in (next(lines(doc['runs'][0])), next(group_lines(doc['runs'][2]))):
            for replacement in ('', line+'\n'+line, line.replace('6.7.1', '7.1.2')):
                with self.assertRaises(ValueError):
                    verify_public(doc, md.replace(line, replacement, 1))
        for key, value in [('highQoS', 'unconfirmed'), ('compareRecords', False),
                           ('engineSha256', '0'*64), ('reportSha256', doc['runs'][0]['reportSha256'])]:
            runs = doc['runs'].copy()
            runs[2] = dict(runs[2], **{key: value})
            with self.assertRaises(ValueError):
                verify_public(dict(doc, runs=runs), md)

    def test_prefix_summary_rejects_incomplete_captures_and_inconsistent_tables(self):
        from prefix_summary import ROOT, check_public, validate_run, verify_public, feature_line
        doc = check_public()
        md = (ROOT/'docs/Launcher.md').read_text(encoding='utf8')
        for entry in doc['runs']:
            cap = entry['capture']
            for change in (dict(files=cap['files']-1), dict(bytes=True), dict(duplicates=1+cap['duplicates']),
                           dict(bytes=1 << 30), dict(filename='private')):
                with self.assertRaises(ValueError):
                    validate_run(dict(entry, capture=dict(cap, **change)))
            for change in (dict(selected=[0, 0]), dict(candidates=[10, 11]), dict(selected=[4001, 4001]),
                           dict(coordinateExcess=[40, 3]), dict(candidates=[1, 1]), dict(extra=[1, 1])):
                with self.assertRaises(ValueError):
                    validate_run(dict(entry, featureRanges=dict(entry['featureRanges'], **change)))
            line = feature_line(entry)
            for replacement in ('', line+'\n'+line, line+' extra'):
                with self.assertRaises(ValueError):
                    verify_public(doc, md.replace(line, replacement))
        a, b = doc['runs']
        for change in (dict(nativeImportsSha256='a'*64), dict(reportSha256=b['summary']['reportSha256']),
                       dict(strictIdentical=True), dict(score=1)):
            with self.assertRaises(ValueError):
                verify_public(dict(doc, runs=[dict(a, summary=dict(a['summary'], **change)), b]), md)

    def test_prefix_regression_requires_the_same_storage_flags_and_particle_width(self):
        from prefix_summary import ROOT, PARTICLES, check_regression, verify_public
        doc = check_regression()
        md = (ROOT/'docs/Metal-Workloads.md').read_text(encoding='utf8')
        with self.assertRaises(ValueError):
            verify_public(doc, md)
        a, b = doc['runs']
        summary = a['summary']
        variant = dict(summary['checks'])
        variant[PARTICLES] = dict(variant[PARTICLES], finalDimensions=[64])
        for change in (dict(linearTextures=1), dict(inheritLinearStorage=False), dict(checks=variant)):
            altered = dict(a, summary=dict(summary, **change))
            with self.assertRaises(ValueError):
                verify_public(dict(doc, runs=[altered, b]), md, regression=True)

    def test_report(self):
        data, proc, row, buf = self.report()
        verify_replays(data, strict=True)
        for obj, field, changed in [
                (proc, 'dispatchDigestsTruncated', True), (row, 'submission', 4), (row, 'selectors', [3]),
                (row, 'status', 'different'), (row, 'differingBuffers', True), (row, 'allocationBytes', 8),
                (row, 'computeBatches', 4), (row, 'copyBatches', 2), (row, 'diagnosticSeconds', float('nan')),
                (buf, 'bytes', True), (buf, 'replaySha256', '7'*64), (buf, 'inputSha256', 'no')]:
            old = obj[field]
            obj[field] = changed
            with self.assertRaises(ValueError, msg=field):
                verify_replays(data)
            obj[field] = old
        buf.update(replaySha256='7'*64, firstDifference=0, lastDifference=15)
        row.update(status='different', differingBuffers=1)
        verify_replays(data)
        with self.assertRaises(ValueError):
            verify_replays(data, strict=True)
        buf['lastDifference'] = 16
        with self.assertRaises(ValueError):
            verify_replays(data)
        proc['computeReplays'] = []
        with self.assertRaises(ValueError):
            verify_replays(data)

    def test_skips_and_missing_submissions(self):
        data, proc, row, _ = self.report()
        proc['computeReplays'] = [dict(submission=3, selectors=row['selectors'],
                                       status='skipped', reason='unsupported-op')]
        verify_replays(data)
        with self.assertRaises(ValueError):
            verify_replays(data, strict=True)
        proc['computeReplays'] = []
        data['computeReplay']['selectors'] = [99]
        verify_replays(data)
        with self.assertRaises(ValueError):
            verify_replays(data, strict=True)

    def test_replay_capture_and_ambiguity(self):
        data, _, row, buf = self.report()
        left = bytes(range(16))
        right = left[:3]+b'---'+left[6:]
        original, changed = [hashlib.sha256(v).hexdigest() for v in (left, right)]
        transfer = dict(offset=0, size=len(left), sha256=original)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'outputs'
            writer = ReadbackCapture(path)
            probe = Replay.__new__(Replay)
            probe.capture, probe.chunk, probe.records, probe.prefixes = writer, 16, True, None
            data['computeReplay'].update(budgetMiB=512, compareRecords=True)
            payload = ct.create_string_buffer(left+right)
            probe.address = ct.addressof(payload)
            probe.staging = 10
            probe.mapping = {7: 12}
            probe._submit = lambda *a, **k: None
            obj = SimpleNamespace(size=16, allocation=16, handle=7)
            with unittest.mock.patch('compute_replay.copy_record', return_value=None):
                a, b, first, last = probe._compare(obj, output=buf)
            self.assertEqual(buf['permutationWidths'], [])
            self.assertEqual((a, b, first, last), (original, changed, 3, 5))
            data['replayCapture'] = writer.summary()
            buf.update(originalSha256=original, replaySha256=changed, firstDifference=3, lastDifference=5)
            row.update(status='different', differingBuffers=1)
            verify_replays(data)
            outputs = replay_buffers(data, path)
            self.assertEqual(outputs, {changed: right})
            self.assertEqual(pair(transfer, row, {original: left}, outputs), (left, right))
            buf['permutationWidths'] = [4]
            with self.assertRaises(ValueError):
                pair(transfer, row, {original: left}, outputs)
            buf['permutationWidths'] = []
            row['buffers'].append(dict(buf, replaySha256=original))
            with self.assertRaises(ValueError):
                pair(transfer, row, {original: left}, outputs)
            row['buffers'].pop()
            (path/(changed+'.readback')).write_bytes(left)
            with self.assertRaises(ValueError):
                replay_buffers(data, path)
            data['replayCapture']['files'] = 2
            with self.assertRaises(ValueError):
                verify_replays(data)


if __name__ == '__main__':
    unittest.main()
