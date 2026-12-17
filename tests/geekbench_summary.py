"""Validate public coverage totals and the documentation table without commercial inputs."""
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from geekbench import INPUTS, PARENT, WORKLOADS, check
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
from readback import record_widths
from verify_geekbench import check_compute_cache


def digest(value):
    check(isinstance(value, str) and re.fullmatch(r'[a-f0-9]{64}', value), 'invalid digest')


def verify_comparison(comparison, runs, *, timed, cache=False):
    a, b = (runs[i] for i in comparison['runs'])
    rows = comparison['workloads']
    check(a['version'] == b['version'] == '6.7.1' and [r['workload'] for r in rows] == WORKLOADS['6.7.1']
          and a['dispatches'] == b['dispatches'] == sum(row['dispatches'] for row in rows)
          and a['hashedBuffers'] == b['hashedBuffers'] == comparison['totals']['readbacks'][1]
          and (a['managedSha256'] == b['managedSha256']) == comparison['readbackDigestMatches'],
          'comparison differs from measured totals')
    for key, totals in comparison['totals'].items():
        check(all(len(row[key]) == 2 and 0 <= row[key][0] <= row[key][1] for row in rows)
              and [sum(row[key][j] for row in rows) for j in range(2)] == totals, 'comparison total ' + key)
    if not timed:
        return
    check(a['backendSha256'] == b['backendSha256'] and a['runtimeRevision'] == b['runtimeRevision']
          and a['nativeImportsSha256'] == b['nativeImportsSha256']
          and all(x['digestRecords'] == (not cache) for x in (a, b)),
          'incompatible timed runs')
    if cache:
        check(a['engine'] == b['engine'] and a['computeCacheSize'] == 0 and b['computeCacheSize'] == 128
              and b['computeCacheHits'] > 0 and a['computePipelines'] == b['computePipelines']
              and all(x['activeCommandBuffers'] == x['liveBlockCopies'] == 0 for x in (a, b)),
              'incompatible pipeline cache runs')
    keys = {'equal', 'groupOnly', 'extentOnly', 'both', 'indirect'}
    check(set(comparison['gridChanges']) == keys and all(
        sum(row['gridChanges'][k] for row in rows) == comparison['gridChanges'][k] for k in keys),
        'bad grid change totals')
    for row, x, y in zip(rows, a['workloads'], b['workloads'], strict=True):
        changes = row['gridChanges']
        check(set(changes) == keys and all(type(n) is int and n >= 0 for n in changes.values())
              and sum(changes.values()) == row['dispatches'] == x['dispatches'] == y['dispatches']
              and changes['indirect'] == x['indirectGridDispatches'] == y['indirectGridDispatches'] == 0,
              'invalid grid comparison')
        different = row.get('changedRecords', {})
        matched, total = row['readbacks']
        check(x['hashedBuffers'] == y['hashedBuffers'] == total and
              (not different if cache else sum(z['mismatches'] for z in different.values()) == total - matched),
              'wrong mismatch total')
        for size, z in different.items():
            widths = z['permutations']
            check(0 < int(size) and set(widths) == {str(i) for i in record_widths(int(size))}
                  and z['mismatches'] > 0 and all(type(n) is int and 0 <= n <= z['mismatches']
                                                  for n in widths.values()), 'invalid permutation counts')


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
        if 'profile' in run:
            prof = run['profile']
            check(prof['intervalMilliseconds'] == 10 and prof['dropped'] == 0
                  and 0 <= prof['unmapped'] <= prof['samples'] <= 524288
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
    verify_comparison(doc['comparison671'], runs, timed=False)
    verify_comparison(doc['comparison671Timed'], runs, timed=True)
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


if __name__ == '__main__':
    raw = (ROOT/'docs/Geekbench-Metal.json').read_text(encoding='utf-8')
    check(not re.search(r'[@/\\]|(?:password|username|hostname|stdout|cmdline|privateKey|https?)', raw, re.I),
          'review the summary for private fields')
    data = json.loads(raw)
    verify_public(data, (ROOT/'docs/Launcher.md').read_text(encoding='utf-8'))
    print('PASS', len(data['packages']), 'packages,', len(data['runs']), 'offline runs and workload table')
