"""Inspect candidate output layouts in two verified offline Geekbench runs.

Run verify_geekbench.py for the original byte comparison. This diagnostic neither
changes its result nor infers a score. Record formats here are hypotheses.
"""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
sys.path.insert(0, str(ROOT/'tools'))
from readback_data import capture_buffers, numeric_delta, overlap, records  # noqa: E402
from verify_geekbench import (check, comparable, ordered_readbacks, stage_windows, verify)  # noqa: E402


def uint(data):
    check(len(data) == 4, 'expected one 32-bit word')
    return int.from_bytes(data, 'little')


def features(buffers):
    """Try a match array with two u32 indices and one opaque 32-bit payload."""
    check(list(map(len, buffers)) == [48000] + [4]*18 + [96000, 4, 96000],
          'unrecognized feature submission')
    count, n, m = (uint(buffers[i]) for i in (1, 18, 20))
    check(count <= 4000 and n <= 4000 and m <= 4000, 'feature count out of range')
    hits, left, right = (buffers[i] for i in (0, 19, 21))
    check(not any(hits[count*12:]) and not any(left[n*24:]) and not any(right[m*24:]),
          'nonempty feature padding')
    pairs = Counter()
    for i, j, payload in struct.iter_unpack('<II4s', hits[:count*12]):
        check(i < n and j < m, 'feature index out of bounds')
        pairs[left[i*24:i*24+24] + right[j*24:j*24+24] + payload] += 1
    # Keep every byte in the declared table, even an all-zero active entry.
    return (Counter(struct.iter_unpack('24s', left[:n*24])),
            Counter(struct.iter_unpack('24s', right[:m*24])), pairs)


def features712(buffers):
    """Check the five-buffer layout separately from the 6.7.1 compact match list."""
    check(list(map(len, buffers)) == [4, 80000, 4, 80000, 48000],
          'unrecognized 7.1.2 feature submission')
    n, m = uint(buffers[0]), uint(buffers[2])
    check(n <= 4000 and m <= 4000, 'feature count out of range')
    left, right, hits = buffers[1], buffers[3], buffers[4]
    check(not any(hits[n*12:]) and not any(left[n*20:]) and not any(right[m*20:]),
          'nonempty feature padding')
    # Each left entry has a row, even if its candidate index is UINT32_MAX.
    # Retain every byte of matched records and multiplicity for both kinds.
    pairs, unmatched = Counter(), Counter()
    for expected, (i, j, payload) in enumerate(struct.iter_unpack('<II4s', hits[:n*12])):
        check(i == expected, 'unexpected left feature index')
        item = left[i*20:(i+1)*20]
        if j == 0xffffffff:
            check(payload == bytes(4), 'nonzero unmatched payload')
            unmatched[item] += 1
        else:
            check(j < m, 'right feature index out of bounds')
            pairs[item + right[j*20:(j+1)*20] + payload] += 1
    return (Counter(struct.iter_unpack('20s', left[:n*20])),
            Counter(struct.iter_unpack('20s', right[:m*20])), pairs, unmatched)


def workloads(data, folder):
    runtime = data['execution']
    decode = {'6.7.1': features, '7.1.2': features712}.get(data['check']['version'])
    check(decode is not None, 'unsupported layout version')
    blobs = capture_buffers(runtime, folder)
    worker = runtime['processes'][1]
    stages = {}
    for stage, (start, stop) in zip(data['check']['stages'], stage_windows(data), strict=True):
        batches = defaultdict(list)
        for row in worker['transferDigests']:
            if row['direction'] == 'readback' and start['submissions'] < row['submission'] <= stop['submissions']:
                batches[row['submission']].append(row)
        stages[stage['workload']] = list(batches.values())

    def single(name, size):
        items = [row for group in stages[name] for row in group if row['size'] == size]
        check(len(items) == 20, 'unexpected number of readbacks')
        return [blobs[item['sha256']] for item in items]

    horizon = [records(item, 12) for item in single('Horizon Detection', 3457440)]
    batches = stages['Feature Matching']
    check(len(batches) == 20, 'unexpected number of feature batches')
    check(all(row['offset'] == 0 for group in batches for row in group), 'unexpected feature offset')
    feature = [decode([blobs[row['sha256']] for row in group]) for group in batches]
    particles = single('Particle Physics', 32768)
    return (horizon, *map(list, zip(*feature, strict=True)), particles)


def compare_series(left, right):
    check(len(left) == len(right) == 20, 'misaligned output series')
    common = [overlap(x, y) for x, y in zip(left, right, strict=True)]
    counts = [row['common'] for row in common]
    return dict(stable=[all(x == v[0] for x in v) for v in (left, right)],
                countRanges=[[min(map(sum_counts, v)), max(map(sum_counts, v))] for v in (left, right)],
                same=sum(x == y for x, y in zip(left, right, strict=True)),
                commonRange=[min(counts), max(counts)])


def sum_counts(histogram):
    return sum(histogram.values())


def analyze(first, left_dir, second, right_dir):
    comparable(first, second, require_counts=False)
    raw = ordered_readbacks(first, second)
    check(raw and all(t['aligned'] for t in raw), 'readback sizes or offsets differ')
    left, right = workloads(first, left_dir), workloads(second, right_dir)
    names = ('horizonNonzero12', 'leftFeatures24', 'rightFeatures24', 'resolvedPairs')
    if first['check']['version'] == '7.1.2':
        names = ('horizonNonzero12', 'leftFeatures20', 'rightFeatures20', 'resolvedPairs', 'unmatchedLeft')
    counts = {name: compare_series(x, y) for name, x, y in zip(names, left[:-1], right[:-1], strict=True)}
    a, b = left[-1], right[-1]
    # Avoid extrapolating the first pair when another repetition differs.
    check(len(set(a)) == len(set(b)) == 1, 'particle outputs vary within a run')
    return dict(rawReadbacks=sum(item['counts'][0] for item in raw),
                rawMatches=sum(item['matches'] for item in raw), repetitions=len(a),
                candidateLayouts=counts, hypotheticalFP32=numeric_delta(a[0], b[0]))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('app', type=Path)
    for prefix in ('first', 'second'):
        p.add_argument(prefix, type=Path)
        p.add_argument(prefix + '_dir', type=Path)
    p.add_argument('--backend', type=Path, default=ROOT/'target/release/reverse_molten.dll')
    p.add_argument('--library', type=Path, default=ROOT/'pebble-lab/build/libc++.1.dylib')
    p.add_argument('--engine', type=Path, required=True)
    p.add_argument('--native-bridge', type=Path)
    p.add_argument('--second-engine', type=Path)
    p.add_argument('--second-backend', type=Path)
    p.add_argument('--second-native-bridge', type=Path)
    p.add_argument('--check-published', action='store_true',
                   help='also check the aggregate counts in docs/Geekbench-Metal.json')
    args = p.parse_args()
    reports = []
    for path, engine, backend, bridge in (
            (args.first, args.engine, args.backend, args.native_bridge),
            (args.second, args.second_engine or args.engine, args.second_backend or args.backend,
             args.second_native_bridge or args.native_bridge)):
        data = json.loads(path.read_text(encoding='utf-8'))
        verify(data, args.app, backend, args.library, engine, bridge)
        reports.append(data)
    result = analyze(reports[0], args.first_dir, reports[1], args.second_dir)
    if args.check_published:
        from verify_geekbench import check_published_pair
        doc = json.loads((ROOT/'docs/Geekbench-Metal.json').read_text(encoding='utf-8'))
        indices = check_published_pair(*reports, doc)
        known = [dict(runs=doc['comparison671Captured']['runs'], **doc['layouts671']),
                 *doc.get('additionalLayouts', [])]
        check(dict(runs=indices, **result) in known, 'candidate layout summary does not match this pair')
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, TypeError, KeyError, IndexError, OSError, OverflowError, struct.error) as exc:
        print('FAIL', type(exc).__name__, 'while checking private readbacks', file=sys.stderr)
        raise SystemExit(1)
