"""Group original 6.7.1 or 7.1.2 Particle Physics readbacks by recorded launch inputs.

Reverify every report with its own backend, CPU engine and native import bridge.
No guest code runs and no input values, paths or buffer hashes are printed.
"""
import argparse
from collections import defaultdict
from itertools import combinations
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from verify_geekbench import (check, published_run, readback_intervals, stage_windows,  # noqa: E402
                              verify, verify_grid_runs)


PARTICLE_COUNTS = {'6.7.1': 200, '7.1.2': 1000}


def launch_width(row, version='7.1.2'):
    """Recover the width only when the complete recorded grid supports it."""
    check(version in PARTICLE_COUNTS, 'unexpected workload version')
    count = PARTICLE_COUNTS[version]
    check(row['count'] == count and not row['indirectGridDispatches'] and not row['unknownFunctions'],
          'unexpected particle batch')
    width, tail = divmod(row['directInvocations'], count * 4096)
    check(not tail and 0 < width <= 1024, 'unexpected particle thread total')
    expected = [[count, 19, 4096, 1, 1, width, 1, 1]]
    # Earlier reports stopped recording individual grids. Test the complete
    # hypothesis against all four digests even if the raw runs are unavailable.
    check(row['gridRuns'] is None or row['gridRuns'] == expected, 'unexpected particle launch')
    verify_grid_runs(dict(row, gridRuns=expected))
    return width


def observation(report):
    version = report['check']['version']
    check(version in PARTICLE_COUNTS, 'unexpected workload version')
    worker = report['execution']['processes'][1]
    spans = [span for step, span in zip(report['check']['stages'], stage_windows(report), strict=True)
             if step['workload'] == 'Particle Physics']
    check(len(spans) == 1, 'missing particle workload')
    start, stop = [s['submissions'] for s in spans[0]]
    work = {s['submission']: s for s in worker['dispatchDigests'] if start < s['submission'] <= stop}
    intervals = dict(readback_intervals(report)).get('Particle Physics')
    check(intervals and len(intervals) == 20, 'incomplete particle readbacks')
    widths, results, signatures = set(), [], []
    for key, reads in intervals:
        check(key and len(reads) == 1, 'missing input signature or output')
        row, = reads
        index = row['submission']
        check(row['size'] == 32768 and not row['offset'] and index not in work
              and work[index-2]['count'] == 2, 'unexpected particle output layout')
        widths.add(launch_width(work[index-1], version))
        signatures.append(key)
        results.append(row['sha256'])
    check(len(widths) == 1, 'width changed during measured repetitions')
    return widths.pop(), tuple(signatures), tuple(results)


def summarize(rows):
    """Compare by full recorded signature, never group by output or width alone."""
    groups = defaultdict(list)
    for number, (width, keys, outputs) in sorted(rows.items()):
        check(len(keys) == len(outputs) == 20 and all(keys), 'missing records')
        groups[keys].append(number)
    check(len(rows) >= 2, 'need multiple measurements')
    different, matched = set(), 0
    equal_outputs = 0
    for i, j in combinations(rows, 2):
        _, a, x = rows[i]
        _, b, y = rows[j]
        if a == b:
            matched += len(x)
            equal_outputs += sum(p == q for p, q in zip(x, y, strict=True))
        else:
            for first, second in zip(a, b, strict=True):
                left, right = dict(first), dict(second)
                different.update(k for k in left.keys() | right.keys() if left.get(k) != right.get(k))
    result = []
    for keys, members in groups.items():
        widths = {rows[i][0] for i in members}
        check(len(widths) == 1, 'same launch digests but different widths')
        result.append(dict(runs=members, threadsPerGroup=widths.pop(), distinctIntervals=len(set(keys)),
                           readbacks=len(members)*20, distinctOutputs=len({d for i in members for d in rows[i][2]})))
    return dict(groups=sorted(result, key=lambda g: g['runs'][0]), changedFields=sorted(different),
                equalInputMatches=equal_outputs, equalInputComparisons=matched,
                distinctOutputs=len({v for _, _, outputs in rows.values() for v in outputs}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('app', type=Path)
    parser.add_argument('--run', action='append', nargs=4, required=True, type=Path,
                        metavar=('REPORT', 'BACKEND', 'ENGINE', 'NATIVE_BRIDGE'))
    parser.add_argument('--library', type=Path, default=ROOT/'pebble-lab/build/libc++.1.dylib')
    parser.add_argument('--check-published', action='store_true')
    args = parser.parse_args()
    doc = json.loads((ROOT/'docs/Geekbench-Metal.json').read_bytes()) if args.check_published else None
    rows, devices, versions, seen = {}, set(), set(), set()
    for n, (path, backend, engine, bridge) in enumerate(args.run):
        raw = path.read_bytes()
        fingerprint = hashlib.sha256(raw).digest()
        check(fingerprint not in seen, 'duplicate report')
        seen.add(fingerprint)
        report = json.loads(raw)
        del raw
        verify(report, args.app, backend, args.library, engine, bridge)
        devices.add(report['check']['device'])
        versions.add(report['check']['version'])
        check(len(versions) == 1, 'different workload versions')
        check(not doc or versions == {'7.1.2'}, 'published particle group requires 7.1.2')
        index = published_run(report, doc) if doc else n
        check(index not in rows, 'duplicate measurement')
        rows[index] = observation(report)
    check(len(devices) == 1, 'different GPUs')
    result = summarize(rows)
    if doc:
        check(result == doc['particle712'], 'particle summary differs')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (KeyError, IndexError, TypeError, ValueError, OSError, OverflowError) as exc:
        print('FAIL', type(exc).__name__, 'while grouping offline particle outputs', file=sys.stderr)
        raise SystemExit(1)
