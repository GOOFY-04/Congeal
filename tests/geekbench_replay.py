"""Compare private replays of three compute workloads with their actual guest readbacks.

No guest dispatch is changed. A successful layout hypothesis does not override a
byte mismatch or certify native results. Only aggregate counts are printed.
"""
import argparse
import hashlib
from collections import defaultdict
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tests'), str(ROOT/'tools')]
from geekbench_readbacks import features, features712, uint  # noqa: E402
from horizon_readbacks import partition, submission  # noqa: E402
from readback_data import capture_buffers, replay_buffers  # noqa: E402
from verify_geekbench import check, stage_windows, verify, verify_grid_runs  # noqa: E402


def pair(transfer, replay, originals, outputs):
    """Accept duplicates only if all candidate bindings produce the same replay bytes."""
    n, digest = transfer['size'], transfer['sha256']
    candidates = [b for b in replay['buffers'] if b['storage'] == 'managed'
                  and b['bytes'] == n and b['originalSha256'] == digest]
    check(transfer['offset'] == 0 and digest in originals and len(originals[digest]) == n,
          'missing synchronized result')
    check(len({b['replaySha256'] for b in candidates}) == 1, 'unknown or ambiguous synchronized output')
    other = candidates[0]['replaySha256']
    before = originals[digest]
    if other == digest:
        return before, before
    after = outputs[other]
    check(len(after) == n, 'wrong replay length')
    # Verify the saved interval against the entire capture independently of
    # the launcher's binary search. Check both edges and unchanged tails.
    first, last = candidates[0]['firstDifference'], candidates[0]['lastDifference']
    check(0 <= first <= last < n and before[first] != after[first] and before[last] != after[last]
          and before[:first] == after[:first] and before[last+1:] == after[last+1:],
          'changed bytes outside reported interval')
    check(all((buf['firstDifference'], buf['lastDifference']) == (first, last) for buf in candidates),
          'recorded byte range differs from capture')
    if any('permutationWidths' in buf for buf in candidates):
        from compute_replay import MAX_RECORD_WINDOW, permutations
        from readback import WIDTHS
        length = MAX_RECORD_WINDOW+max(WIDTHS)-1
        widths = permutations(before[:length], after[:length], n, first, last)
        check(all(buf['permutationWidths'] == widths for buf in candidates), 'record permutation mismatch')
    return before, after


def record_groups(rows):
    """Count fixed-width multiset matches, including differences too large to retain."""
    groups = defaultdict(int)
    for row in rows:
        for buf in row['buffers']:
            if 'firstDifference' not in buf:
                continue
            widths = buf['permutationWidths']
            groups[buf['bytes'], None if widths is None else tuple(widths)] += 1
    return [dict(bytes=size, widths=None if widths is None else list(widths), buffers=count)
            for (size, widths), count in sorted(groups.items(), key=lambda item: (
                item[0][0], item[0][1] is None, item[0][1] or ()))]


def inspect(data, guest_dir, replay_dir):
    runtime = data['execution']
    return inspect_captures(data, capture_buffers(runtime, guest_dir), replay_buffers(runtime, replay_dir))


def inspect_captures(data, originals, outputs, *, on_features=None):
    version = data['check']['version']
    decode = {'6.7.1': features, '7.1.2': features712}.get(version)
    check(decode is not None, 'unrecognized version')
    runtime = data['execution']
    worker = runtime['processes'][1]
    check(not worker['transferDigestsTruncated'] and not worker['dispatchDigestsTruncated'],
          'incomplete transfer or dispatch report')
    launches = {d['submission']: d for d in worker['dispatchDigests']}
    reads, uploads = defaultdict(list), set()
    for item in worker['transferDigests']:
        if item['direction'] == 'readback':
            reads[item['submission']].append(item)
        else:
            uploads.add(item['submission'])
    rows = {r['submission']: r for r in worker['computeReplays']}
    check(len(rows) == len(worker['computeReplays']) == 60, 'expected 60 GPU replays')
    result = {}
    for stage, (start, stop) in zip(data['check']['stages'], stage_windows(data), strict=True):
        name = stage['workload']
        if name not in ('Horizon Detection', 'Feature Matching', 'Particle Physics'):
            continue
        a, b = start['submissions'], stop['submissions']
        submissions = sorted(s for s in rows if a < s <= b)
        expected = {s for s in reads if a < s <= b}
        check(len(submissions) == 20, 'missing GPU replays')
        stats = result[name] = dict(replays=20, identicalReplays=0, dispatches=0, computeBatches=0,
                                    buffers=0, identicalBuffers=0, readbacks=0, identicalReadbacks=0,
                                    peakAllocationBytes=0, oversizedDifferences=0)
        layouts, counts, shapes = [], [], set()
        for s in submissions:
            row, launch = rows[s], launches[s]
            check(row['status'] in ('identical', 'different') and not launch['unknownFunctions']
                  and not launch['indirectGridDispatches'] and s not in reads and s not in uploads,
                  'unrecognized replay or upload pattern')
            verify_grid_runs(launch)
            stats['identicalReplays'] += int(row['status'] == 'identical')
            stats['dispatches'] += launch['count']
            stats['computeBatches'] += row['computeBatches']
            stats['peakAllocationBytes'] = max(stats['peakAllocationBytes'], row['allocationBytes'])
            stats['oversizedDifferences'] += sum(
                'firstDifference' in item and item['bytes'] > runtime['replayCapture']['maxBufferBytes']
                for item in row['buffers'])
            stats['buffers'] += len(row['buffers'])
            stats['identicalBuffers'] += len(row['buffers']) - row['differingBuffers']
            check(all(buf['storage'] == 'managed' for buf in row['buffers']), 'unexpected buffer storage')
            group = []
            for index in range(s+1, s+(3 if name == 'Horizon Detection' else 2)):
                check(index in expected and index not in launches and index not in uploads,
                      'unexpected work between replay and readback')
                group.extend(reads[index])
                expected.remove(index)
            pairs = [pair(r, row, originals, outputs) for r in group]
            stats['readbacks'] += len(group)
            stats['identicalReadbacks'] += sum(x == y for x, y in pairs)
            original, repeated = zip(*pairs, strict=True)
            if name == 'Horizon Detection':
                count, table = group
                shapes.add(tuple(submission(table, count, launch)))
                check(s+4 in expected and s+3 in launches and launches[s+3]['count'] == 1
                      and [t['size'] for t in reads[s+4]] == [94080000], 'missing separate horizon image')
                expected.remove(s+4)
                left, right = partition(*original), partition(*repeated)
                counts.append(uint(original[0]))
                layouts.append(dict(equalCounts=original[0] == repeated[0],
                                    equalActiveMultisets=left[0] == right[0], equalTails=left[3] == right[3]))
            elif name == 'Feature Matching':
                check(launch['count'] == (129 if version == '6.7.1' else 299), 'wrong feature dispatches')
                left, right = decode(original), decode(repeated)
                if on_features is not None:
                    on_features(row['buffers'], original, repeated)
                counts.append(sum(left[2].values()))
                names = ['equalLeftFeatures', 'equalRightFeatures', 'equalResolvedPairs', 'equalUnmatched']
                layouts.append({names[i]: a == b for i, (a, b) in enumerate(zip(left, right, strict=True))})
            else:
                n = 200 if version == '6.7.1' else 1000
                check([len(item) for item in original] == [32768] and len(launch['gridRuns']) == 1,
                      'unexpected particle outputs')
                count, op, x, y, z, width, h, d = launch['gridRuns'][0]
                check((count, op, x, y, z, h, d) == (n, 19, 4096, 1, 1, 1, 1), 'unexpected particle dispatch')
                shapes.add((width,))
        check(not expected and len(shapes) <= 1, 'unmatched readbacks or varying dimensions')
        if runtime['computeReplay'].get('compareRecords'):
            stats['recordGroups'] = record_groups(rows[s] for s in submissions)
        if shapes:
            stats['finalDimensions'] = list(shapes.pop())
        if layouts:
            stats['countRange'] = [min(counts), max(counts)]
            stats['candidateLayout'] = {key: sum(item[key] for item in layouts) for key in layouts[0]}
    check(len(result) == 3, 'incomplete replay summary')
    return result


def inspect_prefixes(data, guest_dir, replay_dir, prefix_dir, digest):
    from feature_prefixes import compare
    from readback_data import replay_prefixes
    from replay_summary import summarize

    runtime = data['execution']
    originals = capture_buffers(runtime, guest_dir)
    outputs = replay_buffers(runtime, replay_dir)
    saved = replay_prefixes(runtime, prefix_dir)
    for proc in runtime['processes']:
        for replay in proc['computeReplays']:
            for buf in replay.get('buffers', ()):
                if 'firstDifference' not in buf:
                    continue
                for side, complete in (('original', originals), ('replay', outputs)):
                    key = side+'PrefixSha256'
                    check(key in buf, 'a mismatch extends beyond the prefix window')
                    full = complete.get(buf[side+'Sha256'])
                    if full is not None:
                        check(len(full) == buf['bytes'] and full.startswith(saved[buf[key]]),
                              'prefix differs from full capture')
    rows = []

    def record(buffers, left, right):
        rows.append(compare(data['check']['version'], buffers, saved, left, right))

    checks = inspect_captures(data, originals, outputs, on_features=record)
    check(len(rows) == 20 and all(r.keys() == rows[0].keys() for r in rows), 'missing feature checks')
    capture = runtime['replayPrefixCapture']
    check(not any(capture[k] for k in ('oversized', 'skipped')), 'incomplete prefix capture')
    return dict(summary=summarize(data, checks, digest),
                capture={k: capture[k] for k in ('files', 'bytes', 'duplicates')},
                featureRanges={k: [min(r[k] for r in rows), max(r[k] for r in rows)] for k in rows[0]})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('app', type=Path)
    p.add_argument('report', type=Path)
    p.add_argument('readbacks', type=Path)
    p.add_argument('replays', type=Path)
    p.add_argument('--backend', type=Path, required=True)
    p.add_argument('--engine', type=Path, required=True)
    p.add_argument('--native-bridge', type=Path, required=True)
    p.add_argument('--prefixes', type=Path, help='also verify prefixes and test the feature scratch layouts')
    p.add_argument('--check-published', action='store_true', help='match this run to a checked public aggregate')
    p.add_argument('--library', type=Path, default=ROOT/'pebble-lab/build/libc++.1.dylib')
    args = p.parse_args()
    raw = args.report.read_bytes()
    data = json.loads(raw)
    verify(data, args.app, args.backend, args.library, args.engine, args.native_bridge)
    digest = hashlib.sha256(raw).hexdigest()
    if args.prefixes:
        result = inspect_prefixes(data, args.readbacks, args.replays, args.prefixes, digest)
        if args.check_published:
            from prefix_summary import check_public, check_regression
            check(result in check_public()['runs'] + check_regression()['runs'],
                  'no matching published prefix check')
    else:
        result = inspect(data, args.readbacks, args.replays)
        if args.check_published:
            from replay_summary import check_public, summarize
            check(summarize(data, result, digest) in check_public()['runs'], 'no matching published replay')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, IndexError, TypeError, OSError, StopIteration) as exc:
        print('FAIL', type(exc).__name__, 'while inspecting GPU replays', file=sys.stderr)
        raise SystemExit(1)
