"""Check an offline harness report against the local Mac bundle and runtime.

Verifies internal consistency without rerunning guest code. Saved counters
cannot authenticate a measurement or validate every numerical result.
"""
import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
from geekbench import INPUTS, PARENT, WORKLOADS, check, verify_inputs  # noqa: E402
from readback import record_widths  # noqa: E402


def sha256(path):
    with path.open('rb') as src:
        return hashlib.file_digest(src, 'sha256').hexdigest()


def check_readbacks(worker):
    """Require consistent cumulative digests when checkpoint hashing was enabled."""
    count = worker.get('hashedBuffers', 0)
    digest = worker.get('managedSha256')
    check(type(count) is int and ((count == 0 and digest is None)
          or (0 < count <= worker['synchronizedBuffers'] and isinstance(digest, str)
              and re.fullmatch('[0-9a-f]{64}', digest))), 'invalid managed buffer digest')
    checkpoints = worker['checkpoints']
    if not any('hashedBuffers' in mark or 'managedSha256' in mark for mark in checkpoints):
        return  # Pre-checkpoint reports may contain only the final aggregate.
    previous, value = 0, None
    for mark in checkpoints:
        current, current_value = mark['hashedBuffers'], mark['managedSha256']
        check(type(current) is int and previous <= current <= count,
              'invalid checkpoint buffer count')
        check((not current and current_value is None) or
              (current and isinstance(current_value, str) and re.fullmatch('[0-9a-f]{64}', current_value)),
              'invalid checkpoint digest')
        check(previous != current or value == current_value, 'changed digest without a readback')
        check(current != count or current_value == digest, 'checkpoint digest differs from final result')
        previous, value = current, current_value


DETAILS = dict(extents='extentSha256', groups='groupSha256', functions='functionSha256',
               constants='constantSha256', limits='limitsSha256')
LAYOUT = dict(threads='threadsSha256', bindings='bindingSha256')
DETAIL_FIELDS = {*DETAILS.values(), *LAYOUT.values(), 'unknownFunctions', 'indirectGridDispatches'}


def check_launch_keys(row, layout=False):
    unknown, indirect = row.get('unknownFunctions'), row.get('indirectGridDispatches')
    check(type(unknown) is type(indirect) is int and 0 <= unknown <= row['count']
          and 0 <= indirect <= row['count'] and (indirect < row['count'] or not row['directInvocations']),
          'invalid dispatch categories')
    for name, key in (DETAILS | LAYOUT if layout else DETAILS).items():
        value = row.get(key)
        if (unknown and name in ('functions', 'constants', 'limits')) or (indirect and name == 'threads'):
            check(key in row and value is None, 'partial pipeline digest')
        else:
            check(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value),
                  'invalid launch digest')


def verify_grid_runs(entry):
    """Reconstruct launch counts and all geometry hashes without importing the guest engine."""
    runs = entry['gridRuns']
    check(isinstance(runs, list) and 1 <= len(runs) <= 65536, 'invalid grid runs')
    count = indirect = threads = 0
    hashes = {key: hashlib.sha256() for key in ('gridSha256', 'extentSha256', 'groupSha256', 'threadsSha256')}
    previous = None
    for row in runs:
        check(isinstance(row, list) and len(row) in (6, 8)
              and all(type(n) is int and n >= 0 for n in row), 'invalid grid run fields')
        n, op, *dims = row
        check(0 < n <= 65536-count and op in (18, 19, 20)
              and len(dims) == (4 if op == 20 else 6) and row[1:] != previous
              and max(dims) < (1 << 64) and max(dims[1:] if op == 20 else dims) < (1 << 32),
              'invalid grid sequence')
        previous = row[1:]
        count += n
        hashes['gridSha256'].update(struct.pack('<I'+'Q'*len(dims), op, *dims)*n)
        hashes['extentSha256'].update(struct.pack('<IQ' if op == 20 else '<I3Q', op, *dims[:-3])*n)
        hashes['groupSha256'].update(struct.pack('<3Q', *dims[-3:])*n)
        if op == 20:
            indirect += n
        else:
            extent = effective_grid(op, dims)
            threads += math.prod(extent)*n
            hashes['threadsSha256'].update(struct.pack('<3Q', *extent)*n)
    check(count == entry['count'] and indirect == entry['indirectGridDispatches']
          and threads == entry['directInvocations'], 'grid run counts disagree')
    for field, digest in hashes.items():
        expected = None if indirect and field == 'threadsSha256' else digest.hexdigest()
        check(expected == entry[field], 'grid run hash disagrees')


def effective_grid(op, dims):
    if op == 18:
        return dims[:3]
    if op == 19:
        return [a*b for a, b in zip(dims[:3], dims[3:])]
    return None


def check_transfers(worker):
    sorted_records = worker.get('digestRecords', False)
    check(type(sorted_records) is bool and (not sorted_records or 'transferDigests' in worker),
          'invalid record diagnostic mode')
    if 'transferDigests' not in worker:
        return
    records = worker['transferDigests']
    truncated = worker['transferDigestsTruncated']
    check(isinstance(records, list) and len(records) <= 16384 and type(truncated) is bool
          and (not truncated or len(records) == 16384), 'invalid transfer log')
    last_submission = dispatches = readbacks = upload_bytes = download_bytes = 0
    for transfer in records:
        number, current = transfer['submission'], transfer['dispatches']
        kind, offset, size = transfer['direction'], transfer['offset'], transfer['size']
        check(type(number) is type(current) is type(offset) is type(size) is int
              and 0 < number <= worker['submissions'] and number >= last_submission
              and dispatches <= current <= worker['dispatches'] and offset >= 0 and size > 0
              and kind in ('upload', 'readback') and re.fullmatch('[0-9a-f]{64}', transfer['sha256']),
              'invalid transfer record')
        if sorted_records and kind == 'readback':
            hashes = transfer.get('recordSha256')
            check(isinstance(hashes, dict) and set(hashes) == {str(n) for n in record_widths(size)}
                  and all(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value)
                          for value in hashes.values()), 'invalid sorted record hashes')
        else:
            check('recordSha256' not in transfer, 'unexpected sorted record hashes')
        if kind == 'upload':
            upload_bytes += size
        else:
            check(offset == 0, 'invalid readback offset')
            readbacks += 1
            download_bytes += size
        last_submission, dispatches = number, current
    # Repeat synchronizations in one command buffer count every copy, but
    # only the final value of each staging allocation can be observed.
    check(readbacks <= worker['hashedBuffers'] and upload_bytes <= worker['managedUploadBytes']
          and download_bytes <= worker['managedReadbackBytes'], 'transfer counters exceeded')
    if not truncated:
        check(readbacks == worker['hashedBuffers'] and upload_bytes == worker['managedUploadBytes']
              and (readbacks != worker['synchronizedBuffers'] or download_bytes == worker['managedReadbackBytes']),
              'missing transfer records')
    if 'dispatchDigests' in worker:
        rows = worker['dispatchDigests']
        partial = worker['dispatchDigestsTruncated']
        check(isinstance(rows, list) and len(rows) <= 16384 and type(partial) is bool
              and (not partial or len(rows) == 16384), 'invalid dispatch log')
        previous = count = 0
        detailed = any(DETAIL_FIELDS.intersection(row) for row in rows)
        layout = any(key in row for row in rows for key in LAYOUT.values())
        grid_runs = any('gridRuns' in row for row in rows)
        num_runs = 0
        omitted = False
        for row in rows:
            bindings = row['inlineBindings']
            check(all(type(row[key]) is int and row[key] >= 0
                      for key in ('submission', 'count', 'directInvocations', 'inlineBindings'))
                  and previous < row['submission'] <= worker['submissions'] and row['count'] > 0
                  and re.fullmatch('[0-9a-f]{64}', row['gridSha256'])
                  and ((not bindings and row['inlineSha256'] is None)
                       or (bindings and re.fullmatch('[0-9a-f]{64}', row['inlineSha256']))),
                  'invalid dispatch record')
            if detailed:
                check_launch_keys(row, layout)
            if grid_runs:
                check(layout and 'gridRuns' in row, 'missing grid run data')
                if row['gridRuns'] is None:
                    check(num_runs + row['count'] > 65536 or omitted, 'premature grid truncation')
                    omitted = True
                else:
                    check(not omitted and isinstance(row['gridRuns'], list)
                          and num_runs+len(row['gridRuns']) <= 65536, 'invalid grid run budget')
                    verify_grid_runs(row)
                    num_runs += len(row['gridRuns'])
            previous = row['submission']
            count += row['count']
        check(count <= worker['dispatches'] if partial else count == worker['dispatches'],
              'dispatch count differs from log')


def check_geometry(worker):
    """Validate cumulative launch counts, independently of bounded diagnostics."""
    fields = ('directInvocations', 'indirectGridDispatches')
    marks = [*worker['checkpoints'], worker]
    if not any(key in mark for mark in marks for key in fields):
        return  # Earlier reports can have only the per-submission digests.
    previous = threads = unknown = 0
    for mark in marks:
        invocations, indirect = (mark.get(key) for key in fields)
        launches = mark['dispatches'] - previous
        check(type(invocations) is type(indirect) is int and invocations >= threads
              and 0 <= indirect-unknown <= launches
              and (invocations == threads or launches > indirect-unknown),
              'inconsistent dispatch geometry')
        previous, threads, unknown = mark['dispatches'], invocations, indirect
    if 'dispatchDigests' in worker:
        rows = iter(worker['dispatchDigests'])
        current = next(rows, None)
        count = total = indirect = 0
        detailed = current is not None and 'indirectGridDispatches' in current
        for mark in marks:
            while current and current['submission'] <= mark['submissions']:
                total += current['directInvocations']
                count += current['count']
                indirect += current.get('indirectGridDispatches', 0)
                current = next(rows, None)
            if current or not worker['dispatchDigestsTruncated']:
                check(count == mark['dispatches'] and total == mark['directInvocations']
                      and (not detailed or indirect == mark['indirectGridDispatches']),
                      'dispatch checkpoint differs from log')
            else:
                check(count <= mark['dispatches'] and total <= mark['directInvocations']
                      and (not detailed or indirect <= mark['indirectGridDispatches']),
                      'dispatch prefix exceeds checkpoint')


def offset_marks(data):
    """Resolve the exact worker messages, even when adjacent writes have equal dispatch totals."""
    test = data['check']
    if 'stageOffsets' not in test:
        return []
    offsets = test['stageOffsets']
    lookup = {m['bytes']: m for m in data['execution']['processes'][1]['checkpoints']}
    check(isinstance(offsets, list) and len(offsets) == len(test['stages']) + 1
          and all(type(n) is int and n in lookup for n in offsets)
          and all(x < y for x, y in zip(offsets, offsets[1:])), 'invalid workload offsets')
    marks = [lookup[n] for n in offsets]
    check(marks[0]['dispatches'] == 0, 'dispatch before first workload')
    for stage, a, b in zip(test['stages'], marks[:-1], marks[1:], strict=True):
        check(b['dispatches'] - a['dispatches'] == stage['dispatches'], 'workload offsets differ from grid totals')
    return marks


def stage_windows(data):
    marks = offset_marks(data)
    if not marks:
        # Historical captures located each boundary by its first matching dispatch total.
        by_count = {}
        for mark in data['execution']['processes'][1]['checkpoints']:
            by_count.setdefault(mark['dispatches'], mark)
        marks = [dict(submissions=0, directInvocations=0, indirectGridDispatches=0)]
        total = 0
        for stage in data['check']['stages']:
            total += stage['dispatches']
            check(total in by_count, 'workload dispatch boundary missing')
            marks.append(by_count[total])
    return zip(marks[:-1], marks[1:], strict=True)


def workload_geometry(data):
    """Return per-workload counts from verified checkpoints or a complete older log."""
    worker = data['execution']['processes'][1]
    rows = worker.get('dispatchDigests')
    cumulative = 'directInvocations' in worker
    if not cumulative and (rows is None or worker['dispatchDigestsTruncated']):
        return []
    result = []
    for stage, (begin, end) in zip(data['check']['stages'], stage_windows(data), strict=True):
        if cumulative:
            count = end['directInvocations'] - begin['directInvocations']
            indirect = end['indirectGridDispatches'] - begin['indirectGridDispatches']
        else:
            subset = [row for row in rows if begin['submissions'] < row['submission'] <= end['submissions']]
            check(sum(row['count'] for row in subset) == stage['dispatches'],
                  'stage dispatch count differs from log')
            count = sum(row['directInvocations'] for row in subset)
            indirect = None  # Older logs omit this distinction.
        result.append(dict(workload=stage['workload'], dispatches=stage['dispatches'],
                           directInvocations=count, indirectGridDispatches=indirect))
    return result


TIMERS = ('backendSeconds', 'sleepSeconds')
COUNTS = ('backendBatches', 'linearTextures', 'computePipelines')


def workload_timings(data):
    """Use the exact stdout lines recognized during capture. No guessed boundaries."""
    worker = data['execution']['processes'][1]
    marks = worker['checkpoints']
    counts = COUNTS
    if 'guestBlockVisits' in worker or any('guestBlockVisits' in m for m in marks):
        counts = (*counts, 'guestBlockVisits')
    gpu_fields = ('gpuTimedBatches', 'gpuNanoseconds')
    gpu = any(key in record for record in [worker, *marks] for key in gpu_fields)
    if gpu:
        counts = (*counts, *gpu_fields)
    detailed = 'guestBlockVisits' in worker or any(k in m for k in (*TIMERS, *counts) for m in marks)
    if detailed:
        previous = dict.fromkeys(('elapsedSeconds', *TIMERS, *counts), 0)
        for mark in [*marks, worker]:
            for key in ('elapsedSeconds', *TIMERS, *counts):
                value = mark.get(key)
                valid = ((type(value) in (float, int) and math.isfinite(value))
                         if key not in counts else type(value) is int)
                check(valid and value >= previous[key], 'invalid checkpoint timing or resource count')
            if gpu:
                timed = mark['gpuTimedBatches'] - previous['gpuTimedBatches']
                nanos = mark['gpuNanoseconds'] - previous['gpuNanoseconds']
                check(timed <= mark['backendBatches'] - previous['backendBatches']
                      and (timed or not nanos), 'inconsistent GPU timestamp coverage')
            # elapsedSeconds rounds to milliseconds, the two components to
            # microseconds. The backend's synchronous wait includes CPU work.
            check(sum(mark[k]-previous[k] for k in TIMERS)
                  <= mark['elapsedSeconds']-previous['elapsedSeconds'] + .00101,
                  'backend and sleep exceed checkpoint interval')
            previous = mark
    boundaries = offset_marks(data)
    if not boundaries:
        return []
    stages = []
    for stage, a, b in zip(data['check']['stages'], boundaries[:-1], boundaries[1:], strict=True):
        record = dict(workload=stage['workload'], elapsedSeconds=round(b['elapsedSeconds']-a['elapsedSeconds'], 3))
        if detailed:
            record.update({k: round(b[k]-a[k], 6) for k in TIMERS})
            record.update({k: b[k]-a[k] for k in counts})
        stages.append(record)
    return stages


def comparable(first, second, *, require_counts=True):
    a, b = first['check'], second['check']
    check(a['mode'] == b['mode'] == 'benchmark' and a['version'] == b['version']
          and first['sha256'] == second['sha256']
          and [s['workload'] for s in a['stages']] == [s['workload'] for s in b['stages']],
          'different benchmark inputs or workload order')
    check(not require_counts or a['stages'] == b['stages'], 'different dispatch counts')
    return first['execution']['processes'][1], second['execution']['processes'][1]


def record_comparison(first, second):
    """Count exact permutations by workload and size. Never infer numerical equivalence."""
    workers = comparable(first, second, require_counts=False)
    if any(not w.get('digestRecords') or w['transferDigestsTruncated'] for w in workers):
        return []

    def intervals(data, worker):
        for start, stop in stage_windows(data):
            previous, end = start['submissions'], stop['submissions']
            yield [(row['submission'] - previous, row) for row in worker['transferDigests']
                   if previous < row['submission'] <= end and row['direction'] == 'readback']

    result = []
    for stage, other, a, b in zip(first['check']['stages'], second['check']['stages'],
                                  *map(intervals, (first, second), workers), strict=True):
        if (stage['dispatches'] != other['dispatches'] or len(a) != len(b)
                or any(x != y or l['size'] != r['size'] for (x, l), (y, r) in zip(a, b))):
            result.append(dict(workload=stage['workload'], aligned=False))
            continue
        counts = {}
        for (_, left), (_, right) in zip(a, b):
            size = left['size']
            if left['sha256'] == right['sha256']:
                check(left['recordSha256'] == right['recordSha256'], 'inconsistent sorted hashes for identical bytes')
                continue
            if size not in counts:
                counts[size] = dict(mismatches=0, permutations={str(n): 0 for n in record_widths(size)})
            row = counts[size]
            row['mismatches'] += 1
            for key in row['permutations']:
                row['permutations'][key] += int(left['recordSha256'][key] == right['recordSha256'][key])
        result.append(dict(workload=stage['workload'], aligned=True, bySize=counts))
    return result


def compare_grid_runs(a, b):
    """Partition paired direct requests by group shape and actual extent."""
    if len(a) != len(b) or not a:
        return None
    result = dict(equal=0, groupOnly=0, extentOnly=0, both=0, indirect=0)
    for (offset, x), (other, y) in zip(a, b):
        if (offset != other or x['count'] != y['count']
                or not x.get('gridRuns') or not y.get('gridRuns')):
            return None
        left, right = iter(x['gridRuns']), iter(y['gridRuns'])
        i = j = 0
        remaining = x['count']
        while remaining:
            if not i:
                i, op1, *dims1 = next(left)
            if not j:
                j, op2, *dims2 = next(right)
            count = min(i, j)
            if 20 in (op1, op2):
                key = 'indirect'
            else:
                groups = dims1[-3:] != dims2[-3:]
                extents = effective_grid(op1, dims1) != effective_grid(op2, dims2)
                key = ('equal', 'groupOnly', 'extentOnly', 'both')[groups + 2*extents]
            result[key] += count
            remaining -= count
            i -= count
            j -= count
    return result


def transfer_comparison(first, second):
    """Compare each stage independently. Never print the underlying transfers."""
    workers = comparable(first, second, require_counts=False)
    if any('transferDigests' not in w or w['transferDigestsTruncated'] for w in workers):
        return []
    launches = all('dispatchDigests' in w and not w['dispatchDigestsTruncated'] for w in workers)
    detailed = launches and all(w['dispatchDigests'] and 'extentSha256' in w['dispatchDigests'][0]
                                for w in workers)
    fields = DETAILS
    if detailed and all('bindingSha256' in w['dispatchDigests'][0] for w in workers):
        fields = DETAILS | LAYOUT

    def intervals(data, worker):
        for start, stop in stage_windows(data):
            previous, end = start['submissions'], stop['submissions']
            # The bridge may iterate independent modified buffers in any
            # order. Compare their multiset within a submission. Readbacks
            # keep the order requested by the guest.
            rows = {'uploads': [], 'readbacks': []}
            for item in worker['transferDigests']:
                if previous < item['submission'] <= end:
                    key = 'uploads' if item['direction'] == 'upload' else 'readbacks'
                    rows[key].append((item['submission']-previous, item['size'], item['offset'], item['sha256']))
            rows['uploads'].sort()
            if launches:
                rows.update(grids=[], inline=[], runs=[])
                if detailed:
                    rows.update({name: [] for name in fields})
                for item in worker['dispatchDigests']:
                    if previous < item['submission'] <= end:
                        position = item['submission']-previous
                        rows['runs'].append((position, item))
                        rows['grids'].append((position, item['count'], item['gridSha256']))
                        if detailed:
                            for name, field in fields.items():
                                rows[name].append((position, item['count'], item[field])
                                                  if item[field] is not None else None)
                        if item['inlineBindings']:
                            rows['inline'].append((position, item['inlineBindings'], item['inlineSha256']))
            yield rows

    report = []
    for stage, other_stage, x, y in zip(first['check']['stages'], second['check']['stages'],
                                        *map(intervals, (first, second), workers), strict=True):
        summary = dict(workload=stage['workload'])
        if stage['dispatches'] != other_stage['dispatches']:
            summary['differentDispatches'] = [stage['dispatches'], other_stage['dispatches']]
            report.append(summary)
            continue
        if launches:
            runs = compare_grid_runs(x.pop('runs'), y.pop('runs'))
            if runs is not None:
                summary['gridChanges'] = runs
        for key, values in x.items():
            other = y[key]
            summary[key] = dict(matches=sum(a is not None and a == b for a, b in zip(values, other)),
                                first=len(values), second=len(other))
            if None in values or None in other:
                summary[key]['unavailable'] = sum(a is None or b is None for a, b in zip(values, other))
        report.append(summary)
    return report


def readback_repeats(data):
    """Group adjacent readback intervals by the inputs visible in one worker.

    An interval ends at a submission with at least one readback. It can
    depend on unobserved state from earlier commands. Never infer correctness
    or determinism from a repeated combination of recorded inputs.
    """
    if data['check']['mode'] != 'benchmark':
        return []
    worker = data['execution']['processes'][1]
    if (worker.get('transferDigestsTruncated', True) or worker.get('dispatchDigestsTruncated', True)
            or not worker.get('transferDigests') or not worker.get('dispatchDigests')):
        return []
    fields = ['count', 'directInvocations', 'gridSha256', 'inlineBindings', 'inlineSha256',
              *DETAILS.values(), *LAYOUT.values()]
    if not all(all(k in item for k in fields) for item in worker['dispatchDigests']):
        return []
    inputs, outputs = defaultdict(list), defaultdict(list)
    for item in worker['transferDigests']:
        if item['direction'] == 'upload':
            inputs[item['submission']].append((item['offset'], item['size'], item['sha256']))
        else:
            outputs[item['submission']].append(item)
    rows = []
    for stage, (start, stop) in zip(data['check']['stages'], stage_windows(data), strict=True):
        begin, end = start['submissions'], stop['submissions']
        launches = [r for r in worker['dispatchDigests'] if begin < r['submission'] <= end]
        changes = sorted(set(r['submission'] for r in launches) |
                         {s for s in inputs.keys() | outputs.keys() if begin < s <= end})
        by_submission = {r['submission']: r for r in launches}
        buckets = defaultdict(list)
        previous, signature, skipped, count = begin, [], 0, 0
        known = True
        for number in changes:
            launch = by_submission.get(number)
            if launch:
                known &= not (launch['unknownFunctions'] or launch['indirectGridDispatches'])
            signature.append((number - previous, tuple(sorted(inputs.get(number, ()))),
                              tuple(launch[k] for k in fields) if launch else ()))
            if number not in outputs:
                continue
            result = outputs[number]
            count += len(result)
            if known:
                key = tuple(signature), tuple(item['size'] for item in result)
                buckets[key].append(result)
            else:
                skipped += len(result)
            previous, signature, known = number, [], True
        groups = []
        for (_, sizes), series in buckets.items():
            if len(series) < 2:
                continue
            variants = []
            for i, (size, values) in enumerate(zip(sizes, zip(*series), strict=True)):
                unique = len({v['sha256'] for v in values})
                if unique > 1:
                    variation = dict(position=i, bytes=size, distinct=unique)
                    if worker.get('digestRecords'):
                        variation['sortedMatches'] = [
                            n for n in record_widths(size)
                            if len({v['recordSha256'][str(n)] for v in values}) == 1]
                    variants.append(variation)
            groups.append(dict(repetitions=len(series), buffers=len(sizes), variable=variants))
        rows.append(dict(workload=stage['workload'], readbacks=count, unavailable=skipped, groups=groups))
    return rows


def compare_readbacks(first, second):
    """Compare two independently verified offline runs with the same inputs."""
    left, right = comparable(first, second)
    check(left.get('hashedBuffers') and right.get('hashedBuffers'), 'both runs need --digest-readbacks')
    check(left['hashedBuffers'] == right['hashedBuffers']
          and left['managedReadbackBytes'] == right['managedReadbackBytes'],
          'different readback sizes or buffer counts')
    if left['managedSha256'] != right['managedSha256']:
        # Common stdout boundaries can locate the first affected workload.
        # Digests are cumulative. A mismatching prefix says nothing about
        # individual buffers beyond that boundary.
        def boundaries(data, worker):
            marks = offset_marks(data) or worker['checkpoints']
            return {m['dispatches']: (m['hashedBuffers'], m['managedSha256'])
                    for m in marks if 'managedSha256' in m}
        x, y = boundaries(first, left), boundaries(second, right)
        end = 0
        for stage in first['check']['stages']:
            end += stage['dispatches']
            if end in x and end in y and x[end] != y[end]:
                raise ValueError('readback digest differs by end of ' + stage['workload'])
        raise ValueError('different managed readback digests')
    return left['hashedBuffers'], left['managedSha256']


def check_imports(runtime, bridge=None):
    """Accept older traces only when none of the new fields are present."""
    processes = runtime['processes']
    digest = runtime.get('nativeImportsSha256')
    if bridge is not None:
        check(digest and sha256(bridge) == digest, 'native import bridge changed or not used')
    fields = ('nativeImports', 'nativeMathCalls', 'nativeAllocatorCalls')
    if any('nativeObjCCalls' in p for p in processes):
        fields += ('nativeObjCCalls',)
    if 'nativeImportsSha256' not in runtime and not any(k in p for p in processes for k in fields):
        return
    enabled = 'nativeImportsSha256' in runtime
    if enabled:
        check(isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest), 'bad native bridge digest')
    for process in processes:
        check(process.get('nativeImports') is enabled, 'inconsistent import bridge')
        for key in fields[1:]:
            n = process.get(key)
            check(type(n) is int and n >= 0 and (enabled or n == 0), 'invalid native call count')


def check_compute_cache(processes):
    fields = ('computeCacheSize', 'computeCacheHits', 'computeCacheEvictions', 'idleComputePipelines')
    if not any(field in p for p in processes for field in fields):
        return
    capacity = processes[0].get(fields[0])
    for p in processes:
        check(all(type(p.get(field)) is int and p[field] >= 0 for field in (*fields, 'computePipelines')),
              'invalid compute cache counters')
        limit, hits, evictions, idle = (p[field] for field in fields)
        check(limit == capacity and limit <= 256 and idle <= limit
              and (limit or not (hits or evictions or idle))
              and hits + evictions + idle <= p['computePipelines']
              and (not hits or hits < p['computePipelines']), 'inconsistent compute cache counters')


def check_linear_storage(processes):
    if not any('inheritLinearStorage' in p or 'linearStorageOverrides' in p for p in processes):
        return
    enabled = processes[0].get('inheritLinearStorage')
    for process in processes:
        count = process.get('linearStorageOverrides')
        check(type(enabled) is bool and process.get('inheritLinearStorage') is enabled
              and type(count) is int and 0 <= count <= process['linearTextures']
              and (enabled or count == 0), 'invalid linear storage override')


def check_profile(proc, images):
    ranges = [[(s.address-im.base, s.address-im.base+s.size) for s in im.segments if s.prot & 4]
              for im in images]
    previous = dict(samples=0, dropped=0, unmapped=0)
    for mark in [*proc.get('checkpoints', []), proc]:
        profile = mark['blockProfile']
        final = mark is proc
        check(set(profile) == {'samples', 'unmapped', 'dropped', 'intervalMilliseconds', 'hotspots'}
              and profile['intervalMilliseconds'] == 10
              and all(type(profile[k]) is int and profile[k] >= 0 for k in previous)
              and isinstance(profile['hotspots'], list) and len(profile['hotspots']) <= (32 if final else 16),
              'bad profile shape')
        seen = set()
        hits, last = 0, profile['samples']
        for item in profile['hotspots']:
            check(set(item) == {'image', 'offset', 'samples'} and all(type(v) is int for v in item.values()),
                  'bad profile entry')
            i, off, n = item['image'], item['offset'], item['samples']
            check(0 <= i < len(ranges) and 0 <= off and off % 4 == 0
                  and any(lo <= off < hi for lo, hi in ranges[i]) and (i, off) not in seen
                  and 0 < n <= last, 'invalid executable image offset or frequency')
            seen.add((i, off))
            last = n
            hits += n
        check(hits + profile['unmapped'] <= profile['samples']
              and (len(seen) == (32 if final else 16) or hits + profile['unmapped'] == profile['samples']),
              'inconsistent hotspot counts')
        if final:
            check(all(previous[k] <= profile[k] for k in previous)
                  and previous['samples']-previous['unmapped'] <= profile['samples']-profile['unmapped'],
                  'checkpoint profiles exceed whole-process totals')
            previous = profile
        else:
            for k in previous:
                previous[k] += profile[k]
        check(previous['samples'] <= 524288 and (not previous['dropped'] or previous['samples'] == 524288)
              and previous['samples']+previous['dropped'] <= mark['guestBlockVisits']//4096, 'bad sample total')


def workload_profiles(data):
    """Aggregate checkpoint deltas. Top counts are lower bounds if a list was clipped."""
    from collections import Counter
    worker = data['execution']['processes'][1]
    if 'blockProfile' not in worker or 'stageOffsets' not in data['check']:
        return []
    rows = []
    for stage, (a, b) in zip(data['check']['stages'], stage_windows(data), strict=True):
        counts = Counter()
        samples = dropped = unmapped = 0
        for mark in worker['checkpoints']:
            if a['bytes'] < mark['bytes'] <= b['bytes']:
                delta = mark['blockProfile']
                samples += delta['samples']
                dropped += delta['dropped']
                unmapped += delta['unmapped']
                for item in delta['hotspots']:
                    counts[item['image'], item['offset']] += item['samples']
        rows.append(dict(workload=stage['workload'], samples=samples, unmapped=unmapped, dropped=dropped,
                         hotspots=counts.most_common(5)))
    return rows


def verify(data, app, backend, library, engine=None, bridge=None):
    test, runtime = data['check'], data['execution']
    version = test['version']
    verify_inputs(app/'Contents', version)
    check(INPUTS[version] == data['sha256'], 'wrong guest digests')
    check(runtime['schema'] == 1 and runtime['backend'] == 'Vulkan'
          and runtime['guestNetwork'] is False, 'wrong mode')
    check(runtime['backendSha256'] == sha256(backend), 'backend changed')
    if engine is not None:
        check(runtime['engineSha256'] == sha256(engine), 'ARM64 engine changed')
    check(runtime['status'] == 'guest-exited' and 'stop' not in runtime, 'guest stopped')
    parent, worker = runtime['processes']
    check_imports(runtime, bridge)
    check_compute_cache(runtime['processes'])
    check_linear_storage(runtime['processes'])
    if any('inlineSliceClock' in p for p in (parent, worker)):
        check(all(type(p.get('inlineSliceClock')) is bool and p.get('guestBlockVisits', 0) > 0
                  for p in (parent, worker)), 'invalid slice clock report')
    code = runtime['exitCode']
    check(type(code) is int and 0 <= code <= 255 and parent['childExitCodes'] == [code]
          and parent['exitCode'] == worker['exitCode'] == code
          and test['cleanExit'] is (code == 0) and test.get('exitCode', code) == code
          and test.get('exitPropagated', True) is True, 'unexpected exit codes')
    check(worker['parent'] == parent['pid'] and parent['parent'] is None
          and parent['forkRequests'] == parent['execRequests'] == parent['waits'] == 1
          and not parent['dispatches'] and not parent['outputBytes'], 'unexpected process tree')
    check(parent['arm64Sha256'] == PARENT[version]
          and worker['arm64Sha256'] == INPUTS[version]['geekbench_aarch64'], 'wrong ARM64 images')
    link = sha256(library)
    if any('blockProfile' in item for p in (parent, worker) for item in [p, *p.get('checkpoints', [])]):
        from image import Image
        linked = Image(library.read_bytes(), dylib=True)
        for proc, name in ((parent, 'geekbench'+version[0]), (worker, 'geekbench_aarch64')):
            check_profile(proc, [Image((app/'Contents'/'Resources'/name).read_bytes()), linked])
    check(all(p['architecture'] == 'arm64' and p['linkedSha256'] == [link]
              and p['enteredMain'] and 'stop' not in p for p in (parent, worker)),
          'wrong guest runtime')
    for proc in (parent, worker):
        if 'libraryInitializers' in proc or 'transitiveLibraries' in proc:
            check(proc.get('linkedLibraries') == 1 and proc.get('transitiveLibraries') == 0
                  and type(proc.get('libraryInitializers')) is int and proc['libraryInitializers'] >= 0
                  and proc['libraryInitializers'] + proc['initializers'] == proc['initialized'],
                  'guest library or constructor counts differ')
    check(worker['deviceEnumerations'] > 0 and worker['device'] == test['device']
          and test['device'] and worker['dispatches'] == test['gpuDispatches'], 'missing device')
    check(test['score'] is None, 'an offline coverage record must not claim a score')
    checkpoints = worker['checkpoints']
    check(0 < len(checkpoints) <= 1024 and checkpoints[-1]['bytes'] <= worker['outputBytes'],
          'invalid output offsets')
    last = dict(bytes=0, dispatches=0, submissions=0, elapsedSeconds=0)
    for item in checkpoints:
        check(last['bytes'] < item['bytes'] and all(
            last[k] <= item[k] <= worker[k] for k in ('dispatches', 'submissions', 'elapsedSeconds')),
            'checkpoint counters out of order')
        last = item
    check_geometry(worker)
    workload_timings(data)
    if test['mode'] == 'list':
        check(test['outcome'] == 'device-listed' and not code
              and not any(worker[k] for k in ('dispatches', 'computePipelines',
                                              'submissions', 'deniedNetworkCalls')),
              'invalid enumeration')
        return
    check(test['mode'] == 'benchmark' and test['outcome'] == 'workloads-complete-offline'
          and test['offlineRequest'] and test['reachedResults'] and worker['deniedNetworkCalls'] > 0
          and not test.get('unverifiedStages', 0), 'incomplete offline run')
    check(worker['backendBatches'] >= worker['submissions'] > 0 and worker['computePipelines'] > 0
          and not worker['pipelineFailures'] and not worker['versionFallbacks']
          and worker['mslRequests'] == worker['acceptedLibraries'] == sum(worker['mslVersions'].values()) > 0
          and worker['managedReadbackBytes'] > 0 and worker['managedUploadBytes'] > 0,
          'incomplete compute pipeline or readback')
    check([s['workload'] for s in test['stages']] == WORKLOADS[version], 'unexpected workload order')
    boundaries = {item['dispatches'] for item in checkpoints}
    total = 0
    for stage in test['stages']:
        check(total in boundaries and type(stage['dispatches']) is int and stage['dispatches'] > 0,
              'workload dispatch boundary missing')
        total += stage['dispatches']
    check(total == worker['dispatches'] == last['dispatches'], 'dispatch total mismatch')
    check_readbacks(worker)
    check_transfers(worker)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('app', type=Path)
    p.add_argument('report', type=Path)
    p.add_argument('--backend', type=Path, default=ROOT/'target/release/reverse_molten.dll')
    p.add_argument('--library', type=Path, default=ROOT/'pebble-lab/build/libc++.1.dylib')
    p.add_argument('--engine', type=Path, help='optionally check the exact engine DLL')
    p.add_argument('--native-bridge', type=Path, help='check the exact native import helper DLL')
    p.add_argument('--compare-readbacks', type=Path, help='also verify a second run and compare GPU readbacks')
    p.add_argument('--geometry', action='store_true', help='show requested direct thread counts per workload')
    p.add_argument('--timings', action='store_true', help='show measured intervals between workload messages')
    p.add_argument('--hotspots', action='store_true', help='show the most sampled guest offsets per workload')
    p.add_argument('--repeats', action='store_true', help='compare readbacks within one complete transfer trace')
    p.add_argument('--second-engine', type=Path, help='optionally check the second engine DLL')
    p.add_argument('--second-backend', type=Path, help='check the second run against a separate backend DLL')
    p.add_argument('--second-native-bridge', type=Path, help='check the second native import helper DLL')
    args = p.parse_args()
    if args.second_engine and not args.compare_readbacks:
        p.error('--second-engine requires --compare-readbacks')
    if args.second_backend and not args.compare_readbacks:
        p.error('--second-backend requires --compare-readbacks')
    if args.second_native_bridge and not args.compare_readbacks:
        p.error('--second-native-bridge requires --compare-readbacks')
    try:
        data = json.loads(args.report.read_text(encoding='utf-8'))
        verify(data, args.app, args.backend, args.library, args.engine, args.native_bridge)
        if args.repeats:
            rows = readback_repeats(data)
            check(rows, 'need a benchmark with complete transfer and launch traces')
            for row in rows:
                total = sum(group['repetitions']*group['buffers'] for group in row['groups'])
                print(row['workload'], 'repeated readbacks', f"{total}/{row['readbacks']}",
                      'unavailable', row['unavailable'])
                for group in row['groups']:
                    for v in group['variable']:
                        print('  buffer', v['position'], v['bytes'], 'bytes, distinct',
                              f"{v['distinct']}/{group['repetitions']}",
                              'stable sorted widths', v.get('sortedMatches', 'not measured'))
        if args.hotspots:
            rows = workload_profiles(data)
            check(rows, 'no captured ARM64 workload profile')
            for row in rows:
                top = ' '.join(f'image{i}+0x{off:x}={n}' for (i, off), n in row['hotspots'])
                print(row['workload'], 'samples', row['samples'], 'unmapped', row['unmapped'],
                      'dropped', row['dropped'], top)
        if args.timings:
            timings = workload_timings(data)
            check(timings, 'no captured workload offsets')
            for row in timings:
                name = row.pop('workload')
                print(name, *(f'{k}={v}' for k, v in row.items()))
        if args.geometry:
            check(data['check']['mode'] == 'benchmark', 'geometry needs a benchmark report')
            geometry = workload_geometry(data)
            check(geometry, 'no cumulative geometry or complete dispatch log')
            for row in geometry:
                indirect = row['indirectGridDispatches']
                print(row['workload'], row['dispatches'], 'dispatches,', row['directInvocations'],
                      'direct threads,', indirect if indirect is not None else 'unknown', 'GPU-selected grids')
        if args.compare_readbacks:
            check(not args.report.samefile(args.compare_readbacks), 'same report supplied twice')
            other = json.loads(args.compare_readbacks.read_text(encoding='utf-8'))
            verify(other, args.app, args.second_backend or args.backend, args.library,
                   args.second_engine, args.second_native_bridge)
            for stage in record_comparison(data, other):
                if not stage['aligned']:
                    print(stage['workload'], 'readbacks do not align', flush=True)
                for size, row in stage.get('bySize', {}).items():
                    print(stage['workload'], size, 'bytes,', row['mismatches'], 'differ, sorted matches by width',
                          row['permutations'] or 'not measured', flush=True)
            for stage in transfer_comparison(data, other):
                name = stage.pop('workload')
                if 'differentDispatches' in stage:
                    x, y = stage['differentDispatches']
                    print(name, f'skipped, {x} vs {y} dispatches', flush=True)
                    continue
                changes = stage.pop('gridChanges', None)
                if changes:
                    print(name, 'individual grids', *(f'{k}={v}' for k, v in changes.items()), flush=True)
                print(name, *(f'{k} {v["matches"]}/{v["first"]}'
                              + (f' ({v["unavailable"]} unknown)' if v.get('unavailable') else '')
                              if v["first"] == v["second"] else
                              f'{k} lengths {v["first"]} vs {v["second"]}' for k, v in stage.items()),
                      flush=True)
            count, digest = compare_readbacks(data, other)
            print('MATCH', count, 'managed readbacks', digest)
    except (OSError, KeyError, TypeError, ValueError, IndexError, AttributeError) as e:
        print('FAIL', str(e) if type(e) is ValueError else type(e).__name__, file=sys.stderr)
        return 1
    print('PASS', data['check']['version'], data['check']['outcome'],
          data['check']['gpuDispatches'], 'dispatches')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
