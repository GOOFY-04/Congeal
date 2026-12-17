"""Check the public GravityMark observations without a GPU or commercial files."""
import hashlib
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
MODE = dict(schema=1, app='GravityMark 1.89 macOS arm64', api='Metal', backend='Vulkan',
            width=1920, height=1080, asteroids=1000000, antialiasing='Temporal',
            presentation='offscreen', mslCeiling='2.3', guestNetwork=False)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def measured(row):
    counts = row['measured']
    check(row['exitCode'] == 0 and row['inputUnchanged'] is True and row['startupVerified'] is True
          and row['verifiedArm64CodePages'] == [130, 3140] and row['pipelineFailures'] == 0
          and row['acceptedLibraries'] == row['mslRequests'] == sum(row['mslVersions'].values())
          and row['versionFallbacks'] == row['mslVersions']['2.3'] > 0, 'invalid GPU coverage')
    for k in ('engineSha256', 'backendSha256', 'nativeImportsSha256', 'sceneBgraSha256',
              'executionSha256', 'timesSha256', 'metricsSha256'):
        check(re.fullmatch('[0-9a-f]{64}', row[k]), 'missing content digest')
    check(re.fullmatch('[0-9a-f]{40}', row['runtimeRevision']), 'invalid revision')
    check(all((type(v) is int and v >= 0) if k != 'backendSeconds'
              else (type(v) is float and math.isfinite(v) and v >= 0)
              for k, v in counts.items()), 'invalid measured counter')
    check(0 < counts['scenePresents'] <= counts['submissions'] <= counts['backendBatches']
          and counts['gpuTimedBatches'] == counts['backendBatches'] and counts['gpuNanoseconds'] > 0
          and 0 < counts['backendSeconds'] <= row['benchmarkSeconds'] < row['elapsedSeconds']
          and counts['scenePresents'] + counts['loadingPresents'] == row['presents']
          and 1 <= row['sceneOrdinal'] <= counts['scenePresents']
          and 1 <= counts['variedFrames'] <= counts['scenePresents']
          and 1 <= counts['distinctFrames'] <= counts['scenePresents'], 'invalid frame or batch totals')
    check(0 < counts['indirectDraws'] <= counts['draws'] and 0 < counts['mrtDraws'] <= counts['draws']
          and 4 <= counts['maxColors'] <= 8 and min(counts['depthPasses'], counts['computeBarriers'],
                                                    counts['dispatches']) > 0, 'incomplete scene')
    timing = row['timing']
    check(timing['intervals'] == counts['scenePresents'] + 1
          and timing['timestamps'] == timing['intervals'] + 1 and timing['passIndices'] == list(range(6))
          and 0 < timing['firstPresentSeconds'] <= timing['maxSeconds'] <= timing['deltaSum']
          and 0 < timing['medianSeconds'] <= timing['maxSeconds'] and timing['measuredSpan'] > 0
          and abs(timing['measuredSpan']-row['benchmarkSeconds']) <= .1
          and abs(timing['intervals']/timing['measuredSpan']-row['fps']) <= .051, 'inconsistent frame timing')
    # Keep the app's score independent from the interval count. The digest
    # binds it to the three measured lines retained in the local evidence.
    check(type(row['score']) is int and row['score'] >= 0
          and row['metricsSha256'] == metrics_digest(row), 'changed application result')
    return counts


def metrics_digest(row):
    lines = f"Score: {row['score']}\nTime: {row['benchmarkSeconds']:.1f} s\nFPS: {row['fps']:.1f}\n"
    return hashlib.sha256(lines.encode('ascii')).hexdigest()


def summarize(summary, execution, work, description, revision):
    """Accept only fields already checked by general_graphics.verify_saved."""
    process, = execution['processes']
    row = dict(runtimeRevision=revision, elapsedSeconds=execution['elapsedSeconds'],
               sceneBgraSha256=summary['scenePresentations'][summary['sceneOrdinal']-1]['bgraSha256'])
    for src, fields in (
        (summary, 'score fps benchmarkSeconds exitCode inputUnchanged startupVerified verifiedArm64CodePages '
                  'executionSha256 timesSha256 sceneOrdinal'),
        (execution, 'engineSha256 backendSha256 nativeImportsSha256'),
        (process, 'presents nativeAllocatorCalls nativeObjCCalls computePipelines textureViews '
                  'pipelineFailures acceptedLibraries mslRequests mslVersions versionFallbacks')):
        row.update({key: src[key] for key in fields.split() if key in src})
    metrics = ''.join(line for line in description.splitlines(keepends=True)
                      if line.startswith(('Score: ', 'Time: ', 'FPS: ')))
    row['metricsSha256'] = hashlib.sha256(metrics.encode('ascii')).hexdigest()
    row['timing'] = {k: summary['frameTimes'][k] for k in (
        'timestamps', 'intervals', 'passIndices', 'deltaSum', 'measuredSpan',
        'firstPresentSeconds', 'medianSeconds', 'maxSeconds')}
    row['measured'] = work.copy()
    for key in ('backendBatches', 'gpuTimedBatches', 'gpuNanoseconds', 'backendSeconds'):
        row['measured'][key] = round(summary['finishCounters'][key]-summary['startCounters'][key], 6)
    measured(row)
    return row


def verify_public(doc, markdown):
    check(set(doc) == set(MODE) | {'device', 'runs'} and all(doc[k] == v for k, v in MODE.items())
          and doc['device'] == 'NVIDIA GeForce RTX 4060 Laptop GPU' and len(doc['runs']) >= 2, 'wrong test mode')
    check(len({r['executionSha256'] for r in doc['runs']}) == len(doc['runs']), 'duplicate execution')
    lines = markdown.splitlines()
    for r in doc['runs']:
        w = measured(r)
        line = (f"| `{r['runtimeRevision'][:7]}` | {r['score']} | {r['fps']:.1f} | {r['benchmarkSeconds']:.1f} | "
                f"{w['loadingPresents']} | {w['scenePresents']} | {w['draws']:,} | {w['dispatches']:,} | "
                f"{w['backendSeconds']:.3f} | {w['gpuNanoseconds']/1e9:.3f} |")
        check(line in lines, 'GravityMark table differs from the checked summary')


if __name__ == '__main__':
    raw = (ROOT/'docs/GravityMark-Runs.json').read_text(encoding='utf-8')
    check(not re.search(r'[@/\\]|(?:password|username|hostname|stdout|cmdline|privateKey|https?)', raw, re.I),
          'review the summary for private fields')
    doc = json.loads(raw)
    verify_public(doc, (ROOT/'docs/Launcher.md').read_text(encoding='utf-8'))
    print('PASS', len(doc['runs']), 'GravityMark Metal runs and documentation table')
