"""Inspect candidate counts and threadgroup geometry in captured Horizon Detection runs.

This diagnostic never changes an output, substitutes dispatch sizes or infers a score.
It accepts only the observed three-readback layout. Files remain local.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from geekbench_readbacks import compare_series, uint  # noqa: E402
from readback_data import capture_buffers, records  # noqa: E402
from verify_geekbench import (check, comparable, published_run, stage_windows, verify,  # noqa: E402
                              verify_grid_runs)


def partition(count, table):
    """Interpret the first count records as active, including duplicates and zeros."""
    width = 12
    n = uint(count)
    check(0 < len(table) <= 4 << 20 and len(table) % width == 0 and n <= len(table)//width,
          'invalid line buffer or count')
    stop = width * n
    head, tail = table[:stop], table[stop:]
    active = Counter(row[0] for row in struct.iter_unpack('12s', head))
    # Count all nonzero records in the tail, including holes. Record only
    # aggregate diagnostics, never the candidate lines themselves.
    unused = sum(records(tail, width).values()) if tail else 0
    return active, unused, hashlib.sha256(head).digest(), hashlib.sha256(tail).digest()


def submission(table, count, launch):
    check(count['size'] == 4 and table['size'] == 3457440 and
          count['direction'] == table['direction'] == 'readback' and
          count['offset'] == table['offset'] == 0 and
          table['submission'] == count['submission'] + 1 and
          table['dispatches'] == count['dispatches'] and
          count['submission'] == launch['submission'] + 1 and launch['count'] == 10,
          'unrecognized launch and readback sequence')
    verify_grid_runs(launch)
    repeats, op, *dims = launch['gridRuns'][-1]
    check(repeats == 1 and op == 19 and len(dims) == 6 and min(dims) > 0
          and dims[2] == dims[5] == 1, 'expected a 2D threadgroup dispatch')
    return dims


def inspect_capture(data, folder):
    check(data['check']['version'] in ('6.7.1', '7.1.2'), 'unsupported version')
    runtime = data['execution']
    blobs = capture_buffers(runtime, folder)
    worker = runtime['processes'][1]
    windows = [bounds for stage, bounds in zip(data['check']['stages'], stage_windows(data), strict=True)
               if stage['workload'] == 'Horizon Detection']
    check(len(windows) == 1 and not worker['dispatchDigestsTruncated'], 'missing horizon workload')
    start, stop = (m['submissions'] for m in windows[0])
    launches = {item['submission']: item for item in worker['dispatchDigests']
                if start < item['submission'] <= stop}
    reads = [item for item in worker['transferDigests'] if item['direction'] == 'readback'
             and start < item['submission'] <= stop]
    check(len(reads) == 60, 'expected 20 complete repetitions')
    series, shapes, tails, heads, padding, keys = [], set(), set(), set(), [], set()
    for counter, table, image in zip(reads[::3], reads[1::3], reads[2::3], strict=True):
        start = counter['submission']
        launch = launches[start - 1]
        check(start not in launches and start + 1 not in launches and
              image['submission'] == start + 3 and image['size'] == 94080000 and
              image['offset'] == 0 and image['dispatches'] == table['dispatches'] + 1,
              'unexpected intervening work')
        shapes.add(tuple(submission(table, counter, launch)))
        check(launch['functionSha256'] and not launch['unknownFunctions'], 'unresolved functions')
        keys.add(launch['functionSha256'])
        active, unused, h, t = partition(blobs[counter['sha256']], blobs[table['sha256']])
        series.append(active)
        heads.add(h)
        tails.add(t)
        padding.append(unused)
    check(len(shapes) == len(keys) == 1, 'varying launch inside one run')
    x, y, _, w, h, _ = shapes.pop()
    sizes = [sum(item.values()) for item in series]
    report = dict(groups=[x, y], threadsPerGroup=[w, h], countRange=[min(sizes), max(sizes)],
                  trailingNonzeroRange=[min(padding), max(padding)], distinctPrefixes=len(heads),
                  distinctTails=len(tails), stablePrefixMultiset=all(row == series[0] for row in series))
    return report, series, keys.pop()


def compare(left, right):
    a, first, key1 = left
    b, second, key2 = right
    check(key1 == key2, 'different function sequences')
    stats = compare_series(first, second)
    return dict(captures=[a, b], commonActiveRange=stats['commonRange'], identicalActive=stats['same'],
                repetitions=len(first))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('app', type=Path)
    p.add_argument('first', type=Path)
    p.add_argument('first_dir', type=Path)
    p.add_argument('second', type=Path)
    p.add_argument('second_dir', type=Path)
    p.add_argument('--backend', type=Path, default=ROOT/'target/release/reverse_molten.dll')
    p.add_argument('--library', type=Path, default=ROOT/'pebble-lab/build/libc++.1.dylib')
    p.add_argument('--native-bridge', type=Path)
    p.add_argument('--engine', type=Path, required=True)
    p.add_argument('--second-engine', type=Path)
    p.add_argument('--second-backend', type=Path)
    p.add_argument('--second-native-bridge', type=Path)
    p.add_argument('--check-published', action='store_true')
    args = p.parse_args()
    first, second = [json.loads(file.read_bytes()) for file in (args.first, args.second)]
    verify(first, args.app, args.backend, args.library, args.engine, args.native_bridge)
    verify(second, args.app, args.second_backend or args.backend, args.library, args.second_engine or args.engine,
           args.second_native_bridge or args.native_bridge)
    comparable(first, second, require_counts=False)
    result = compare(inspect_capture(first, args.first_dir), inspect_capture(second, args.second_dir))
    if args.check_published:
        doc = json.loads((ROOT/'docs/Geekbench-Metal.json').read_bytes())
        indices = [published_run(report, doc) for report in (first, second)]
        check(dict(runs=indices, **result) in doc['horizonComparisons'], 'published comparison differs')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, TypeError, KeyError, IndexError, OSError, OverflowError, struct.error) as exc:
        print('FAIL', type(exc).__name__, 'while inspecting private captures', file=sys.stderr)
        raise SystemExit(1)
