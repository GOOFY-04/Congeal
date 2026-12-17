"""Validate public coverage totals and the documentation table without commercial inputs."""
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
sys.path.insert(0, str(ROOT/'tests'))
from geekbench import INPUTS, PARENT, WORKLOADS, check  # noqa: E402
from readback import record_widths  # noqa: E402
from verify_geekbench import HOST_COUNTS, check_compute_cache  # noqa: E402
from verify_cpu import check_placement  # noqa: E402


def digest(value):
    check(isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value), 'invalid digest')


def verify_host_work(run):
    stages = run['workloads']
    for key in HOST_COUNTS:
        check(all(type(w[key]) is int and w[key] >= 0 for w in [run, *stages])
              and sum(w[key] for w in stages) <= run[key], 'inconsistent CPU count ' + key)
    check(all(w['nativeAllocatorCalls'] <= w['allocatorImports'] for w in [run, *stages]),
          'native allocator calls exceed imports')
    check(run['activeCommandBuffers'] == run['liveBlockCopies'] == run['liveBlockByrefs'] ==
          run['pendingCompilationCallbacks'] == run['pendingDispatchJobs'] == 0, 'unfinished GPU or CPU work')
    if 'cpuPlacement' in run:
        prof = run['profile']
        check_placement(dict(cpuPlacement=run['cpuPlacement'], processes=[dict(blockProfile=prof)]))
        for sample in [prof, *stages]:
            counts = sample['cpuSamples']
            check(set(counts) == {'highest', 'other', 'unknown'}
                  and all(type(x) is int and x >= 0 for x in counts.values())
                  and sum(counts.values()) == (prof['samples'] if sample is prof else sample['profileSamples']),
                  'invalid CPU class samples')
        check(all(sum(w['cpuSamples'][k] for w in stages) <= n for k, n in prof['cpuSamples'].items()),
              'sampled more CPUs than recorded')


def verify_comparison(comparison, runs, *, timed, cache=False, cross_revision=False, captured=False):
    a, b = (runs[i] for i in comparison['runs'])
    rows = comparison['workloads']
    check(a['version'] == b['version'] and [r['workload'] for r in rows] == WORKLOADS[a['version']]
          and a['dispatches'] == b['dispatches'] == sum(row['dispatches'] for row in rows)
          and a['hashedBuffers'] == b['hashedBuffers'] == comparison['totals']['readbacks'][1]
          and (a['managedSha256'] == b['managedSha256']) == comparison['readbackDigestMatches'],
          'comparison differs from measured totals')
    for key, totals in comparison['totals'].items():
        check(all(len(row[key]) == 2 and 0 <= row[key][0] <= row[key][1] for row in rows)
              and [sum(row[key][j] for row in rows) for j in range(2)] == totals, 'comparison total ' + key)
    if not timed:
        return
    if cross_revision:
        check(a['runtimeRevision'] != b['runtimeRevision'] and a['digestRecords'] == b['digestRecords']
              and a['inheritLinearStorage'] == b['inheritLinearStorage'], 'incompatible revisions')
    else:
        check(a['version'] == '6.7.1' and a['backendSha256'] == b['backendSha256']
              and a['runtimeRevision'] == b['runtimeRevision']
              and a['nativeImportsSha256'] == b['nativeImportsSha256']
              and all(x['digestRecords'] == (not cache and not captured) for x in (a, b)), 'incompatible timed runs')
    if captured:
        check(a['engine'] == b['engine'] and a['computeCacheSize'] == b['computeCacheSize'] == 128
              and a['inheritLinearStorage'] == b['inheritLinearStorage']
              and all(x['gridDispatchesRecorded'] == x['dispatches'] for x in (a, b)),
              'incompatible private captures')
    if cache:
        check(a['engine'] == b['engine'] and a['computeCacheSize'] == 0 and b['computeCacheSize'] == 128
              and b['computeCacheHits'] > 0 and a['computePipelines'] == b['computePipelines']
              and all(x['activeCommandBuffers'] == x['liveBlockCopies'] == 0 for x in (a, b)),
              'incompatible pipeline cache runs')
    keys = {'equal', 'groupOnly', 'extentOnly', 'both', 'indirect'}
    check(set(comparison['gridChanges']) == keys and all(
        sum(row['gridChanges'][k] for row in rows if 'gridChanges' in row) ==
        comparison['gridChanges'][k] for k in keys),
        'bad grid change totals')
    covered = comparison.get('gridDispatchesCompared', a['dispatches'])
    check(covered == sum(comparison['gridChanges'].values())
          and (covered == a['dispatches'] or (cross_revision and 0 <= covered < a['dispatches'])),
          'inconsistent detailed grid coverage')
    for row, x, y in zip(rows, a['workloads'], b['workloads'], strict=True):
        check(row['dispatches'] == x['dispatches'] == y['dispatches'], 'inconsistent dispatch count')
        if 'gridChanges' in row:
            changes = row['gridChanges']
            check(set(changes) == keys and all(type(n) is int and n >= 0 for n in changes.values())
                  and sum(changes.values()) == row['dispatches']
                  and changes['indirect'] == x['indirectGridDispatches'] == y['indirectGridDispatches'] == 0,
                  'invalid grid comparison')
        different = row.get('changedRecords', {})
        matched, total = row['readbacks']
        window = row['intervals']
        same, same_differ, changed_differ = (window[k] for k in
                                            ('sameInputs', 'differentWithSameInputs', 'differentWithChangedInputs'))
        no_inputs = window['noUploadsOrDispatches']
        no_inputs_differ = window['differentWithoutUploadsOrDispatches']
        fields = window['changedFields']
        check(all(type(n) is int for n in (same, same_differ, changed_differ, no_inputs, no_inputs_differ))
              and 0 <= no_inputs_differ <= no_inputs <= total
              and 0 <= same_differ <= same <= total - no_inputs
              and 0 <= changed_differ <= total - same - no_inputs
              and same_differ + changed_differ + no_inputs_differ == total - matched
              and fields.keys() <= {'dispatches', 'schedule', 'uploads', 'inline', 'grid', 'extents',
                                   'groups', 'functions', 'constants', 'limits', 'threads', 'bindings'}
              and all(type(n) is int and 0 < n <= changed_differ for n in fields.values())
              and sum(fields.values()) >= changed_differ, 'invalid readback intervals')
        check(x['hashedBuffers'] == y['hashedBuffers'] == total and
              (sum(z['mismatches'] for z in different.values()) == total - matched
               if a['digestRecords'] else not different),
              'wrong mismatch total')
        for size, z in different.items():
            widths = z['permutations']
            check(0 < int(size) and set(widths) == {str(i) for i in record_widths(int(size))}
                  and z['mismatches'] > 0 and all(type(n) is int and 0 <= n <= z['mismatches']
                                                  for n in widths.values()), 'invalid permutation counts')


def verify_layouts(doc, markdown):
    pair = doc['comparison671Captured']
    verify_comparison(pair, doc['runs'], timed=True, captured=True)
    runs = [doc['runs'][i] for i in pair['runs']]
    for run in runs:
        capture = run['readbackCapture']
        check(set(capture) == {'files', 'bytes', 'duplicates', 'oversized', 'skipped',
                               'maxBufferBytes', 'maxFiles', 'maxBytes'}
              and all(type(value) is int and value >= 0 for value in capture.values())
              and 0 < capture['bytes'] <= capture['maxBytes'] == 128 << 20
              and 0 < capture['files'] <= capture['maxFiles'] == 4096
              and capture['maxBufferBytes'] == 4 << 20 and not capture['skipped']
              and capture['files'] + capture['duplicates'] + capture['oversized'] == run['hashedBuffers'],
              'inconsistent readback capture totals')
    d = doc['layouts671']
    n = d['repetitions']
    check(pair['totals']['readbacks'] == [d['rawMatches'], d['rawReadbacks']] and n == 20
          and f"{d['rawMatches']} of {d['rawReadbacks']} raw readbacks" in markdown,
          'layout and raw totals differ')
    masks = d['candidateLayouts']
    check(set(masks) == {'horizonNonzero12', 'leftFeatures24', 'rightFeatures24', 'resolvedPairs'},
          'incorrect set of candidate layouts')
    for k, row in masks.items():
        low, high = row['commonRange']
        (a, b), (c, e) = row['countRanges']
        check(row['stable'] == [True, True] and a == b and c == e and 0 <= low == high <= min(a, c)
              and row['same'] == (n if a == c == high else 0), 'invalid multiset comparison')
        if k == 'horizonNonzero12':
            check(high < a == c and f'{low:,} of {a:,} nonzero records' in markdown,
                  'incorrect horizon layout summary')
        else:
            check(row['same'] == n and high > 0, 'inconsistent feature records')
    fp = d['hypotheticalFP32']
    check(fp['words'] == 8192 and fp['wordsWithDifferentBits'] == fp['nonfinitePairs'] ==
          fp['signedZeroChanges'] == fp['maxAbsolute'] == fp['maxRelative'] == 0
          and sum(fp['ulp'].values()) == fp['ulp']['zero'] == fp['words'],
          'unexpected particle comparison')
    check(set(d) == {'rawReadbacks', 'rawMatches', 'repetitions', 'candidateLayouts', 'hypotheticalFP32'},
          'unexpected layout details')


def verify_particle_groups(doc, markdown):
    summary = doc['particle712']
    groups = summary['groups']
    seen, comparisons = set(), 0
    for group in groups:
        indices = group['runs']
        width = group['threadsPerGroup']
        check(len(indices) >= 2 and sorted(set(indices)) == indices and not seen.intersection(indices)
              and group['readbacks'] == len(indices)*20 and group['distinctIntervals'] == 2
              and group['distinctOutputs'] == 1 and width in (64, 128), 'invalid particle group')
        seen.update(indices)
        for i in indices:
            run = doc['runs'][i]
            check(i >= 0 and run['version'] == '7.1.2'
                  and any(w['workload'] == 'Particle Physics' and w['hashedBuffers'] == 20
                          and w['dispatches'] == 21444 for w in run['workloads']), 'unexpected particle inputs')
        line = f"| {', '.join(map(str, indices))} | {width} | {group['readbacks']} | {group['distinctOutputs']} |"
        check(line in markdown.splitlines(), 'wrong particle group table')
        comparisons += math.comb(len(indices), 2)*20
    check(len(groups) == summary['distinctOutputs'] == 2
          and {row['threadsPerGroup'] for row in groups} == {64, 128}
          and summary['equalInputMatches'] == summary['equalInputComparisons'] == comparisons
          and summary['changedFields'] == ['bindings', 'constants', 'grid', 'groups', 'limits', 'threads'],
          'invalid cross-run particle comparison')


def verify_additional_layouts(doc, markdown):
    seen = set()
    for layout in doc.get('additionalLayouts', []):
        i, j = layout['runs']
        runs = doc['runs']
        check(0 <= i < j < len(runs) and (i, j) not in seen, 'invalid layout indices')
        seen.add((i, j))
        a, b = runs[i], runs[j]
        check(a['version'] == b['version'] and layout['repetitions'] == 20
              and all(r['readbackCapture']['skipped'] == 0 and r['hashedBuffers'] ==
                      sum(r['readbackCapture'][k] for k in ('files', 'duplicates', 'oversized'))
                      for r in (a, b)), 'missing captured inputs')
        pair = next((item for key, item in doc.items() if key.startswith('comparison')
                     and item['runs'] == [i, j]), None)
        check(pair is not None, 'missing strict comparison for layouts')
        verify_comparison(pair, runs, timed=True, cross_revision=True)
        check(pair['totals']['readbacks'] == [layout['rawMatches'], layout['rawReadbacks']]
              and f"{b['elapsedSeconds']:,.3f} seconds" in markdown, 'wrong comparison totals or elapsed time')
        data = layout['candidateLayouts']
        dense = a['version'] == '7.1.2'
        expected = {'leftFeatures20', 'rightFeatures20', 'unmatchedLeft'} if dense else {
            'leftFeatures24', 'rightFeatures24'}
        check(set(data) == expected | {'horizonNonzero12', 'resolvedPairs'}, 'wrong feature layout')
        for row in data.values():
            (x, y), (u, v) = row['countRanges']
            low, high = row['commonRange']
            check(row['stable'] == [True, True] and x == y and u == v
                  and 0 <= low == high <= min(x, u) and row['same'] == (20 if x == u == low else 0),
                  'inconsistent feature record counts')
        if dense:
            for side in (0, 1):
                counts = {key: row['countRanges'][side][0] for key, row in data.items()}
                check(counts['resolvedPairs'] + counts['unmatchedLeft'] == counts['leftFeatures20']
                      and max(counts['leftFeatures20'], counts['rightFeatures20']) <= 4000,
                      'unaccounted dense feature rows')
        fp = layout['hypotheticalFP32']
        check(fp['words'] == 8192 and sum(fp['ulp'].values()) + fp['nonfinitePairs'] == fp['words']
              and 0 <= fp['signedZeroChanges'] <= fp['wordsWithDifferentBits'] <= fp['words']
              and fp['maxAbsolute'] >= 0 and 0 <= fp['maxRelative'] <= 2, 'invalid particle totals')
        particle = next(row for row in pair['workloads'] if row['workload'] == 'Particle Physics')
        check(particle['readbacks'] == [0 if fp['wordsWithDifferentBits'] else 20, 20],
              'particle comparison differs from raw digest')


def verify_counted_outputs(doc, markdown):
    measured = doc['comparison671Pages']
    runs = doc['runs']
    verify_comparison(measured, runs, timed=True, cross_revision=True)
    previous, updated = (runs[i] for i in measured['runs'])
    check(previous['version'] == '6.7.1' and previous['engine'] != updated['engine']
          and previous['backendSha256'] == updated['backendSha256']
          and previous['nativeImportsSha256'] == updated['nativeImportsSha256']
          and previous['computeCacheSize'] == updated['computeCacheSize'] == 128
          and previous['computeCacheHits'] == updated['computeCacheHits']
          and all(r['gridDispatchesRecorded'] == r['dispatches'] and
                  r['gpuTimedBatches'] == r['backendBatches'] > 0 for r in (previous, updated)),
          'mismatched 6.7.1 engine comparison')
    check(measured['totals']['readbacks'] == [560, 660] and '560/660' in markdown
          and f"{100*(1-updated['elapsedSeconds']/previous['elapsedSeconds']):.1f}% less" in markdown,
          'incorrect page timing or raw totals')
    pairs = doc['horizonComparisons']
    check(len(pairs) >= 2 and pairs[0]['runs'] == doc['comparison671Captured']['runs']
          and pairs[1]['runs'] == measured['runs'], 'unexpected counted comparisons')
    seen = {}
    for pair in pairs:
        n = pair['repetitions']
        low, high = pair['commonActiveRange']
        check(n == 20 and len(pair['captures']) == len(pair['runs']) == 2
              and 0 <= low == high and len(set(pair['runs'])) == 2, 'invalid horizon pair')
        lengths = []
        for i, capture in zip(pair['runs'], pair['captures'], strict=True):
            check(type(i) is int and 0 <= i < len(runs) and seen.setdefault(i, capture) == capture,
                  'inconsistent capture identity')
            r = runs[i]
            a, b = capture['groups']
            x, y = capture['threadsPerGroup']
            length, end = capture['countRange']
            unused, last = capture['trailingNonzeroRange']
            check(all(type(v) is int and v > 0 for v in (x, y, a, b))
                  and x*y <= 1024 and length == end and 0 <= high <= length <= a*b
                  and 0 <= unused == last and length + unused <= 3457440//12
                  and capture['distinctPrefixes'] == n and capture['distinctTails'] == 1
                  and capture['stablePrefixMultiset'] is True and r['readbackCapture']['skipped'] == 0,
                  'invalid active record comparison')
            lengths.append(length)
            line = (f"| {i} | {r['elapsedSeconds']:,.3f} | {r['hostThreadNanoseconds']/1e9:,.3f} | "
                    f"{r['gpuNanoseconds']/1e9:.3f} | {a} × {b} | {x} × {y} | {length} | {unused:,} |")
            check(line in markdown, 'counted output table mismatch')
        check(pair['identicalActive'] == (n if lengths == [high, high] else 0), 'wrong overlap')


def verify_ordered_outputs(comparison, runs, markdown):
    indices = comparison['runs']
    check(len(indices) == 2 and all(type(i) is int for i in indices)
          and 0 <= indices[0] < indices[1] < len(runs), 'invalid ordered comparison indices')
    a, b = [runs[i] for i in indices]
    check(a['version'] == b['version'] == '7.1.2' and any(x['dispatches'] != y['dispatches'] for x, y in
              zip(a['workloads'], b['workloads'], strict=True))
          and a['managedReadbackBytes'] == b['managedReadbackBytes'] ==
          sum(w['bytes'] for w in comparison['workloads']), 'wrong ordered readback totals')
    for row, left, right in zip(comparison['workloads'], a['workloads'], b['workloads'], strict=True):
        check(row['workload'] == left['workload'] == right['workload'] and row['aligned'] is True
              and row['dispatches'] == [left['dispatches'], right['dispatches']]
              and row['counts'] == [left['hashedBuffers'], right['hashedBuffers']]
              and row['counts'][0] == row['counts'][1] and 0 <= row['matches'] <= row['counts'][0]
              and type(row['bytes']) is int and row['bytes'] > 0, 'invalid ordered readback comparison')
    matched = sum(w['matches'] for w in comparison['workloads'])
    check(sum(row['counts'][0] for row in comparison['workloads']) == a['hashedBuffers'] == b['hashedBuffers']
          and f"{matched:,} of {b['hashedBuffers']:,} readbacks identical" in markdown
          and (matched == b['hashedBuffers']) == (a['managedSha256'] == b['managedSha256']),
          'inconsistent ordered readbacks')


def verify_public(doc, markdown):
    check(doc['schema'] == 2 and doc['backend'] == 'Vulkan' and doc['guestNetwork'] is False
          and doc['score'] is None, 'wrong coverage summary mode')
    digest(doc['libcxxSha256'])
    for value in doc['engineSha256'].values():
        digest(value)
    check(set(doc['packages']) == set(INPUTS), 'missing package')
    for version, package in doc['packages'].items():
        digest(package['archiveSha256'])
        check(package['resourcesSha256'] == INPUTS[version] and package['parentArm64Sha256'] == PARENT[version],
              'input digests disagree')
        listing = package['deviceList']
        check(listing['outcome'] == 'device-listed' and listing['exitCode'] == listing['dispatches'] == 0,
              'invalid list result')
    runs = doc['runs']
    check(runs, 'missing runs')
    for item in [*runs, doc['strictStorage712'], *(p['deviceList'] for p in doc['packages'].values())]:
        check(item['engine'] in doc['engineSha256'] and re.fullmatch(r'[a-f0-9]{40}', item['runtimeRevision']),
              'missing runtime identity')
        digest(item['backendSha256'])
        if 'nativeImportsSha256' in item:
            digest(item['nativeImportsSha256'])
    for run in runs:
        check(run['outcome'] == 'workloads-complete-offline' and run['reachedResults'] is True
              and run['score'] is None and run['deniedNetworkCalls'] > 0 and run['guestExitCode'] == 255,
              'invalid offline outcome')
        check(0 < run['submissions'] <= run['backendBatches'] and run['computePipelines'] > 0
              and run['acceptedLibraries'] == sum(run['mslVersions'].values()) > 0
              and run['versionFallbacks'] == run['pipelineFailures'] == 0, 'missing GPU coverage')
        digest(run['managedSha256'])
        if 'workloads' not in run:
            continue  # The original two log files predate exact workload timings.
        workloads = run['workloads']
        check_compute_cache([run])
        if 'hostThreadNanoseconds' in run or 'cpuPlacement' in run:
            verify_host_work(run)
        if 'gridRunLimit' in run:
            check(run['gridRunLimit'] == 524288 and 0 <= run['gridDispatchesRecorded'] <= run['dispatches'],
                  'inconsistent grid run coverage')
        if 'profile' in run:
            prof = run['profile']
            if 'checkpointCapacity' in prof:
                check(prof['checkpointCapacity'] == 524288 and (not prof['dropped'] or prof['samples'] >= 524288),
                      'invalid checkpoint profile limit')
            else:
                check(prof['samples'] <= 524288 and (not prof['dropped'] or prof['samples'] == 524288),
                      'invalid process profile limit')
            check(prof['intervalMilliseconds'] == 10 and type(prof['dropped']) is int and prof['dropped'] >= 0
                  and 0 <= prof['unmapped'] <= prof['samples']
                  and prof['samples'] + prof['dropped'] <= run['guestBlockVisits']//4096
                  and all(type(w.get('profileDropped', 0)) is int and w.get('profileDropped', 0) >= 0
                          for w in workloads)
                  and sum(w.get('profileDropped', 0) for w in workloads) <= prof['dropped']
                  and sum(w['profileSamples'] for w in workloads) <= prof['samples']
                  and all(0 <= w['topBlockSamples'] <= w['profileSamples'] for w in workloads),
                  'invalid guest sampling totals')
        check([w['workload'] for w in workloads] == WORKLOADS[run['version']], 'unexpected workload order')
        if 'gpuTimedBatches' in run or 'gpuNanoseconds' in run:
            for counter in ('gpuTimedBatches', 'gpuNanoseconds'):
                check(all(type(w[counter]) is int and w[counter] >= 0 for w in workloads)
                      and sum(w[counter] for w in workloads) == run[counter], 'invalid GPU total')
            check(all(w['gpuTimedBatches'] <= w['backendBatches'] and
                      (w['gpuTimedBatches'] or not w['gpuNanoseconds']) for w in workloads)
                  and sum(w['guestBlockVisits'] for w in workloads) <= run['guestBlockVisits'],
                  'inconsistent device or guest counters')
        for k in ('dispatches', 'directInvocations', 'indirectGridDispatches', 'hashedBuffers', 'linearTextures',
                  'backendBatches', 'computePipelines', 'submissions'):
            check(all(type(w[k]) is int and w[k] >= 0 for w in workloads)
                  and sum(w[k] for w in workloads) == run[k], 'invalid aggregate ' + k)
        check(all(w['dispatches'] > 0 and w['hashedBuffers'] > 0 and w['elapsedSeconds'] + .00101 >=
                  w['backendSeconds'] + w['sleepSeconds'] >= 0 for w in workloads), 'incomplete GPU stage')
        check(math.isclose(sum(w['backendSeconds'] for w in workloads), run['backendSeconds'], abs_tol=.00001)
              and sum(w['elapsedSeconds'] for w in workloads) <= run['elapsedSeconds'] + .01,
              'invalid aggregate timing')
        overrides = run['linearStorageOverrides']
        check(0 <= overrides <= run['linearTextures'] and (not overrides or run['inheritLinearStorage']),
              'invalid texture policy')
    verify_layouts(doc, markdown)
    verify_counted_outputs(doc, markdown)
    verify_additional_layouts(doc, markdown)
    verify_particle_groups(doc, markdown)
    verify_comparison(doc['comparison671'], runs, timed=False)
    verify_comparison(doc['comparison671Timed'], runs, timed=True)
    for name in ('comparison712Timed', 'comparison671Profile', 'comparison671Norm', 'comparison712Norm'):
        verify_comparison(doc[name], runs, timed=True, cross_revision=True)
    norm = doc['comparison671Norm']
    left, right = (runs[i] for i in norm['runs'])
    totals = norm['totals']
    check(left['version'] == '6.7.1' and left['computeCacheSize'] == right['computeCacheSize'] == 128
          and left['computeCacheHits'] == right['computeCacheHits']
          and f"{totals['readbacks'][0]} of {totals['readbacks'][1]} readbacks matched" in markdown
          and f"{right['elapsedSeconds']:.3f} seconds" in markdown,
          'incorrect 6.7.1 repeat comparison')
    repeat = doc['comparison712Norm']
    left, right = (runs[i] for i in repeat['runs'])
    matched, total = repeat['totals']['readbacks']
    check(left['version'] == '7.1.2' and left['computeCacheSize'] == right['computeCacheSize'] == 128
          and right['gpuTimedBatches'] == right['backendBatches'] > 0
          and right['gridDispatchesRecorded'] == left['gridDispatchesRecorded'] == right['dispatches']
          and right['profile']['dropped'] == 0 and right['linearStorageOverrides'] == 1
          and right['linearStorageOverrideSources'] == dict(default=0, storageMode=0, resourceOptions=1)
          and f"{matched:,} of {total:,} readbacks matched byte for byte" in markdown
          and f"{right['elapsedSeconds']:,.3f} seconds" in markdown
          and f"{right['gpuNanoseconds']/1e9:,.3f} GPU seconds" in markdown,
          'incorrect 7.1.2 repeat comparison')
    pair = doc['comparison671Cache']
    verify_comparison(pair, runs, timed=True, cache=True)
    for index in pair['runs']:
        r = runs[index]
        line = (f"| {r['computeCacheSize']} | {r['computePipelines']:,} | {r['computeCacheHits']:,} | "
                f"{r['computeCacheEvictions']:,} | {r['elapsedSeconds']:.3f} | "
                f"{r['backendSeconds']:.3f} | {r['gpuNanoseconds']/1e9:.3f} |")
        check(line in markdown.splitlines(), 'timed 6.7.1 cache table differs from summary')
    strict = doc['strictStorage712']
    check(strict['outcome'] == 'incomplete' and strict['completedWorkloads'] == 8
          and strict['blockedWorkload'] == 'Path Tracer' and strict['score'] is None, 'invalid strict run')
    first = next(run for run in runs if run['version'] == '7.1.2')
    for w in first['workloads']:
        line = (f"| {w['workload']} | {w['dispatches']:,} | {w['hashedBuffers']:,} | "
                f"{w['elapsedSeconds']:,.3f} | {w['backendSeconds']:,.3f} |")
        check(line in markdown.splitlines(), 'documentation workload differs from summary')
    timed = next(run for run in runs if run['version'] == '7.1.2' and 'profile' in run)
    for w in timed['workloads']:
        line = (f"| {w['workload']} | {w['elapsedSeconds']:,.3f} | {w['gpuNanoseconds']/1e9:.3f} | "
                f"{w['gpuTimedBatches']:,} | {w['profileSamples']:,} |")
        check(line in markdown.splitlines(), 'timed 7.1.2 table differs from summary')
    pair = doc['comparison712Timed']
    baseline, cached = (runs[j] for j in pair['runs'])
    check(baseline['version'] == '7.1.2' and cached['computeCacheSize'] == 128
          and cached['computeCacheHits'] > 0, 'invalid timed cache comparison')
    for w, v, k in zip(baseline['workloads'], cached['workloads'], pair['workloads'], strict=True):
        line = (f"| {w['workload']} | {w['elapsedSeconds']:,.3f} | {v['elapsedSeconds']:,.3f} | "
                f"{v['gpuNanoseconds']/1e9:.3f} | {k['readbacks'][0]:,}/{k['readbacks'][1]:,} | "
                f"{k['grids'][0]:,}/{k['grids'][1]:,} |")
        check(line in markdown.splitlines(), '7.1.2 pipeline table differs from summary')
    seen = set()
    for comparison in (doc['orderedOutputs'], *doc.get('additionalOrderedOutputs', [])):
        verify_ordered_outputs(comparison, runs, markdown)
        key = tuple(comparison['runs'])
        check(key not in seen, 'duplicate ordered comparison')
        seen.add(key)
    b = runs[doc['orderedOutputs']['runs'][1]]
    for version, host in [('6.7.1', runs[doc['comparison671Profile']['runs'][1]]), ('7.1.2', b)]:
        check(host['version'] == version and host['cpuPlacement']['status'] == 'selected', 'missing CPU run')
        for v in host['workloads']:
            line = (f"| {v['workload']} | {v['elapsedSeconds']:,.3f} | {v['hostThreadNanoseconds']/1e9:,.3f} | "
                    f"{v['gpuNanoseconds']/1e9:.3f} | {v['allocatorImports']:,} | {v['nativeObjCCalls']:,} |")
            check(line in markdown.splitlines(), 'CPU table differs from summary')


if __name__ == '__main__':
    raw = (ROOT/'docs/Geekbench-Metal.json').read_text(encoding='utf-8')
    check(not re.search(r'[@/\\]|(?:password|username|hostname|stdout|cmdline|privateKey|https?)', raw, re.I),
          'review the summary for private fields')
    data = json.loads(raw)
    verify_public(data, (ROOT/'docs/Launcher.md').read_text(encoding='utf-8'))
    print('PASS', len(data['packages']), 'packages,', len(data['runs']), 'offline runs and workload table')
