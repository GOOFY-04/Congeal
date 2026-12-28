"""Check the public GravityMark observations without a GPU or commercial files."""
import hashlib
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from import_counts import check_fast_imports  # noqa: E402

MODE = dict(schema=2, app='GravityMark 1.89 macOS arm64', api='Metal', backend='Vulkan',
            width=1920, height=1080, asteroids=1000000, antialiasing='Temporal',
            presentation='offscreen', guestNetwork=False)


def check(condition, message):
    if not condition:
        raise ValueError(message)


WORKER_TIMES = ('validationWorkerFrames', 'validationWorkerCpuNanoseconds', 'validationWaitNanoseconds')
READBACK_TIMES = ('readbackWorkerFrames', 'readbackWorkerNanoseconds', 'readbackWaitNanoseconds')
INLINE_READBACK = ('readbackInlineFrames', 'readbackInlineNanoseconds', 'readbackWaitNanoseconds')
AFTER_SUBMIT = 'readbackAfterSubmitFrames'
DEFERRED_TIMES = ('deferredCommands', 'deferredNanoseconds', 'deferredWaitNanoseconds')


def readback_times(counts, frames, seconds, required=False, overlap=False, *, presentations=None):
    """All requested readbacks after the synchronous first must have been joined."""
    if presentations is None:
        presentations = frames
    inline = any(k in counts for k in (*INLINE_READBACK[:2], AFTER_SUBMIT))
    overlap = overlap or inline or any(k in counts for k in DEFERRED_TIMES)
    if not required and not overlap and not any(k in counts for k in READBACK_TIMES):
        return {}
    names = INLINE_READBACK if inline else READBACK_TIMES
    values = [counts.get(k) for k in names]
    check(all(type(v) is int and v >= 0 for v in values) and values[0] == frames - 1
          and max(values[1:]) < (seconds + 1)*1e9
          and (min(values[1:]) > 0 if values[0] else not any(values[1:])),
          'invalid parallel readback')
    result = dict(zip(names, values))
    if inline:
        joined = counts.get(AFTER_SUBMIT)
        check(not any(k in counts for k in READBACK_TIMES[:2])
              and type(joined) is int and 0 <= joined <= values[0] and values[1] <= values[2],
              'invalid inline readback')
        result[AFTER_SUBMIT] = joined
    if overlap:
        deferred = [counts.get(k) for k in DEFERRED_TIMES]
        check(all(type(v) is int and v >= 0 for v in deferred)
              and 0 < deferred[0] < presentations and min(deferred[1:]) > 0
              and sum(deferred[1:]) < (seconds+1)*1e9, 'invalid scheduled presentation timing')
        result.update(zip(DEFERRED_TIMES, deferred))
    return result


def worker_times(counts, frames, native, seconds, required=False):
    """Accept a single bounded observer only if every post-first frame was checked."""
    if not required and not any(k in counts for k in WORKER_TIMES):
        return {}
    values = [counts.get(k) for k in WORKER_TIMES]
    check(native and all(type(v) is int and v >= 0 for v in values)
          and values[0] == frames-1 and max(values[1:]) < (seconds+1)*1e9
          and (values[0] or not any(values[1:])), 'invalid parallel validation')
    return dict(zip(WORKER_TIMES, values))


def add_pacing(row, raw, summary, execution):
    """Attach only checked timing aggregates. Leave the original GPU observations intact."""
    from gravitymark_result import frame_pacing, frame_times

    check(hashlib.sha256(raw).hexdigest() == row['timesSha256'], 'wrong pacing file')
    process, = execution['processes']
    if 'cpuPlacement' in execution:
        row['cpuPlacement'] = execution['cpuPlacement']
    if 'hostThreadNanoseconds' in process:
        row['hostThreadNanoseconds'] = process['hostThreadNanoseconds']
    timing = frame_times(raw)
    check(all(timing[k] == v for k, v in row['timing'].items()), 'unexpected timing data')
    row['pacing'] = frame_pacing(raw)
    w = row['measured']
    if w['distinctFrames'] != w['scenePresents']:
        row['repeatedTransitions'] = repeated_transitions(raw, summary['scenePresentations'])
    row['longestBatchSeconds'] = process['longestBatchSeconds']
    if 'firstFrameCounters' in summary:
        start, first, end = [summary[key] for key in ('startCounters', 'firstFrameCounters', 'finishCounters')]
        for key in ('backendBatches', 'gpuTimedBatches', 'gpuNanoseconds'):
            check(all(type(mark.get(key)) is int for mark in (start, first, end))
                  and 0 <= start[key] <= first[key] <= end[key] <= process[key]
                  and end[key]-start[key] == row['measured'][key], 'invalid first frame '+key)
        batches = first['backendBatches']-start['backendBatches']
        check(0 < batches == first['gpuTimedBatches']-start['gpuTimedBatches'],
              'missing first frame GPU timestamps')
        row['measured']['firstFrameGpuNanoseconds'] = first['gpuNanoseconds']-start['gpuNanoseconds']


def repeated_transitions(raw, scenes):
    """Check repeated hashes against independently timed dark pass boundaries."""
    from gravitymark_result import _timed_rows
    rows = _timed_rows(raw)[2:]
    check(len(rows) == len(scenes), 'incomplete scene timings')
    groups = {}
    for i, scene in enumerate(scenes):
        groups.setdefault(scene['bgraSha256'], []).append(i)
    repeats = []
    for indices in groups.values():
        if len(indices) < 2:
            continue
        matches = []
        for i in indices:
            frame = scenes[i]
            check((i == 0 or rows[i][3] > rows[i-1][3]) and frame['interiorColors'] == 1
                  and frame['interiorLitPixels'] == 0 and not frame['variedInterior']
                  and min(frame['draws'], frame['dispatches'], frame['submissions']) > 0,
                  'repeated readback outside a dark pass transition')
            matches.append(dict(ordinal=i+1, passIndex=rows[i][3], draws=frame['draws'],
                                dispatches=frame['dispatches'], submissions=frame['submissions']))
        repeats.append(matches)
    return repeats


def check_transitions(row):
    """Every repeated hash needs pass-boundary evidence in a timed report."""
    w = row['measured']
    repeats = w['scenePresents']-w['distinctFrames']
    if not repeats:
        check('repeatedTransitions' not in row, 'unexpected repeated transitions')
        return
    groups = row.get('repeatedTransitions')
    check(isinstance(groups, list) and groups, 'missing repeated transitions')
    marks = []
    fields = ('draws', 'dispatches', 'submissions')
    for group in groups:
        check(isinstance(group, list) and len(group) >= 2, 'invalid repeated group')
        for mark in group:
            check(isinstance(mark, dict) and set(mark) == {'ordinal', 'passIndex', *fields}
                  and all(type(v) is int for v in mark.values())
                  and 1 <= mark['ordinal'] <= w['scenePresents']
                  and mark['passIndex'] in row['timing']['passIndices']
                  and all(0 < mark[k] <= w[k] for k in fields), 'invalid repeated transition')
            marks.append((mark['ordinal'], mark['passIndex']))
    ordered = sorted(marks)
    check(len(marks)-len(groups) == repeats and len(marks) <= w['scenePresents']-w['variedFrames']
          and all(a < b and i < j for (a, i), (b, j) in zip(ordered, ordered[1:])),
          'inconsistent repeated transitions')


def check_pacing(row):
    p, w, t = row['pacing'], row['measured'], row['timing']
    n = w['scenePresents']-1
    check(isinstance(p, dict) and set(p) == {
              'intervals', 'p95Us', 'p99Us', 'maxUs', 'atLeast250ms', 'atLeast1s'}
          and all(type(v) is int and v >= 0 for v in p.values()) and p['intervals'] == n > 0
          and p['p95Us'] <= p['p99Us'] <= p['maxUs'] <= round(t['maxSeconds']*1e6)
          and 0 <= p['atLeast1s'] <= p['atLeast250ms'] <= n,
          'invalid frame pacing')
    for key, limit in (('atLeast250ms', 250_000), ('atLeast1s', 1_000_000)):
        for value, percentile in (('maxUs', 100), ('p95Us', 95), ('p99Us', 99)):
            check((p[value] >= limit) == (p[key] > n*(100-percentile)//100),
                  'inconsistent long frame counts')
    if 'hostThreadNanoseconds' in row:
        total = row['hostThreadNanoseconds']
        check(type(total) is int and 0 <= w.get('hostThreadNanoseconds', 0) <= total
              and 0 < total < (row['elapsedSeconds']+.1)*1e9, 'invalid main thread CPU counter')
    if 'cpuPlacement' in row:
        from verify_cpu import check_placement
        observed = [dict(blockProfile=dict(cpuSamples=row['cpuSamples']))] if 'cpuSamples' in row else []
        check_placement(dict(cpuPlacement=row['cpuPlacement'], processes=observed))
    check(type(row['longestBatchSeconds']) in (float, int)
          and 0 < row['longestBatchSeconds'] <= row['elapsedSeconds'], 'invalid backend duration')
    if 'hostThreadNanoseconds' in w:
        check(0 < w.get('firstFrameGpuNanoseconds', 0) <= w['gpuNanoseconds'], 'missing first frame GPU time')


def measured(row):
    counts = row['measured']
    check(row['exitCode'] == 0 and row['inputUnchanged'] is True and row['startupVerified'] is True
          and row['verifiedArm64CodePages'] == [130, 3140] and row['pipelineFailures'] == 0
          and row['acceptedLibraries'] == row['mslRequests'] == sum(row['mslVersions'].values()) == 294,
          'invalid GPU coverage')
    if row['mslCeiling'] == '2.3':
        check(row['mslVersions'] == {'1.2': 4, '2.3': 290} and row['versionFallbacks'] == 290
              and 'metalManifestSha256' not in row and not row.get('manifestHits'), 'wrong language ceiling')
    else:
        check(row['mslCeiling'] is None and row['mslVersions'] == {'1.2': 4, '3.0': 290}
              and row['manifestHits'] == 294 and row['distinctSources'] == 244
              and row['manifestMisses'] == row['diskCacheHits'] == row['versionFallbacks'] == 0
              and re.fullmatch('[0-9a-f]{64}', row['metalManifestSha256']), 'wrong exact libraries')
    for k in ('engineSha256', 'backendSha256', 'nativeImportsSha256', 'sceneBgraSha256',
              'executionSha256', 'timesSha256', 'metricsSha256'):
        check(re.fullmatch('[0-9a-f]{64}', row[k]), 'missing content digest')
    check(re.fullmatch('[0-9a-f]{40}', row['runtimeRevision']), 'invalid revision')
    if 'pixelStatsSha256' in row:
        check(isinstance(row['pixelStatsSha256'], str) and re.fullmatch('[0-9a-f]{64}', row['pixelStatsSha256']),
              'invalid pixel statistics digest')
    worker_times(counts, counts['scenePresents'], 'pixelStatsSha256' in row, row['benchmarkSeconds'])
    if readback_times(counts, counts['scenePresents'], row['benchmarkSeconds']):
        check(counts['readbackWaitNanoseconds'] <=
              counts['drawableReadbackNanoseconds'] - counts['firstFrameDrawableReadbackNanoseconds'],
              'invalid drawable readback wait')
        if 'deferredCommands' in counts:
            check(counts['deferredWaitNanoseconds'] <=
                  counts['waitNanoseconds'] - counts['firstFrameWaitNanoseconds'],
                  'invalid scheduled command wait')
    if ('pixelStatsSha256' in row or 'validationNanoseconds' in counts or
            'firstFrameValidationNanoseconds' in counts):
        check(0 < counts.get('firstFrameValidationNanoseconds', 0) <= counts.get('validationNanoseconds', 0)
              < (row['benchmarkSeconds']+1)*1e9, 'invalid validation time')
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
    batched = counts.get('batchedIndirectDraws', 0)
    check_fast_imports(row, draws=row.get('totalBatchedDraws', batched))
    check(batched <= counts['indirectDraws'] and batched <= row.get('totalBatchedDraws', batched),
          'inconsistent native Objective-C counts')
    if 'batchedComputeBindings' in row or 'hostThreadNanoseconds' in counts:
        for k in ('hostThreadNanoseconds', 'guestBlockVisits', 'batchedComputeBindings',
                  'packNanoseconds', 'recordNanoseconds', 'commitNanoseconds', 'waitNanoseconds'):
            check(0 <= counts.get('firstFrame' + k[0].upper() + k[1:], -1) <= counts.get(k, -1),
                  'inconsistent first frame observation')
        check(0 < counts['hostThreadNanoseconds'] <= (row['benchmarkSeconds'] + 1) * 1e9
              and counts['batchedComputeBindings'] <= row['batchedComputeBindings']
              and sum(counts[k] for k in ('recordNanoseconds', 'commitNanoseconds', 'waitNanoseconds'))
              <= counts['backendSeconds'] * 1e9 + 1500, 'invalid submission timing')
    if 'compactIndirectRecordsSaved' in counts or 'firstFrameCompactIndirectRecordsSaved' in counts:
        saved = counts.get('compactIndirectRecordsSaved')
        first = counts.get('firstFrameCompactIndirectRecordsSaved')
        check(type(saved) is int and type(first) is int and 0 <= first <= saved <= batched,
              'invalid number of compact indirect draw records')
    if 'multiDrawIndirectDraws' in counts or 'multiDrawIndirectCalls' in counts:
        grouped = counts.get('multiDrawIndirectDraws', -1)
        calls = counts.get('multiDrawIndirectCalls', -1)
        prefix = counts.get('firstFrameMultiDrawIndirectDraws', -1)
        first_calls = counts.get('firstFrameMultiDrawIndirectCalls', -1)
        check(0 <= first_calls <= calls and 2*first_calls <= prefix <= grouped <= counts['indirectDraws']
              and 2*(calls-first_calls) <= grouped-prefix
              and bool(first_calls) == bool(prefix) and bool(calls-first_calls) == bool(grouped-prefix),
              'invalid multi-draw totals')
    for key in ('batchedIndexedDraws', 'batchedInlineBytesCalls', 'batchedRenderRanges', 'batchedRangeRecords',
                'batchedTextureQueries'):
        if key in counts:
            check(0 <= counts.get('firstFrame' + key[0].upper() + key[1:], -1) <= counts[key] <= row.get(key, -1),
                  'invalid render message count')
    if 'reusedBindingChecks' in counts or 'reusedBindingChecks' in row:
        limit = sum(counts.get(k, 0) for k in
                    ('batchedComputeBindings', 'batchedRenderBindings', 'batchedRenderStates', 'batchedComputeDispatches',
                     'batchedIndexedDraws', 'batchedRangeRecords')) - counts.get('batchedRenderRanges', 0)
        check(0 <= counts.get('firstFrameReusedBindingChecks', -1) <= counts.get('reusedBindingChecks', -1)
              <= min(limit, row.get('reusedBindingChecks', -1)), 'invalid resource reuse count')
    if 'batchedAttachmentCalls' in counts or 'batchedAttachmentCalls' in row:
        check(0 <= counts.get('firstFrameBatchedAttachmentCalls', -1) <= counts.get('batchedAttachmentCalls', -1)
              <= row.get('batchedAttachmentCalls', -1), 'invalid attachment count')
    if 'batchedRenderStates' in counts or 'batchedRenderStates' in row:
        check(0 <= counts.get('firstFrameBatchedRenderStates', -1) <= counts.get('batchedRenderStates', -1)
              <= row.get('batchedRenderStates', -1), 'invalid render state count')
    if 'batchedRenderBindings' in counts or 'batchedRenderBindings' in row:
        check(0 <= counts.get('firstFrameBatchedRenderBindings', -1) <= counts.get('batchedRenderBindings', -1)
              <= row.get('batchedRenderBindings', -1), 'invalid render binding count')
    for key, total in (('batchedComputeDispatches', 'dispatches'), ('batchedComputeBarriers', 'computeBarriers')):
        if key in row or key in counts:
            check(0 <= counts.get('firstFrame' + key[0].upper() + key[1:], -1) <= counts.get(key, -1)
                  <= min(row.get(key, -1), counts[total]), 'invalid compute batch count')
    if 'drawableReadbackNanoseconds' in counts or 'firstFrameDrawableReadbackNanoseconds' in counts:
        check(0 < counts.get('firstFrameDrawableReadbackNanoseconds', 0) <=
              counts.get('drawableReadbackNanoseconds', 0) < (row['benchmarkSeconds']+1)*1e9,
              'invalid drawable readback timing')
    timing = row['timing']
    check(timing['intervals'] == counts['scenePresents'] + 1
          and timing['timestamps'] == timing['intervals'] + 1 and timing['passIndices'] == list(range(6))
          and 0 < timing['firstPresentSeconds'] <= timing['maxSeconds'] <= timing['deltaSum']
          and 0 < timing['medianSeconds'] <= timing['maxSeconds'] and timing['measuredSpan'] > 0
          and abs(timing['measuredSpan']-row['benchmarkSeconds']) <= .1
          and abs(timing['intervals']/timing['measuredSpan']-row['fps']) <= .051, 'inconsistent frame timing')
    if 'pacing' in row or 'longestBatchSeconds' in row:
        check('pacing' in row and 'longestBatchSeconds' in row, 'missing frame timing')
        check_pacing(row)
        check_transitions(row)
    # Keep the app's score independent from the interval count. The digest
    # binds it to the three measured lines retained in the local evidence.
    check(type(row['score']) is int and row['score'] >= 0
          and row['metricsSha256'] == metrics_digest(row), 'changed application result')
    if 'highQoS' in row:
        check(row['highQoS'] in ('selected', 'inherited', 'unavailable', 'unconfirmed'), 'invalid CPU QoS')
    if 'frameSamples' in row:
        samples = row['frameSamples']
        check(1 <= len(samples) <= 7 and samples[0]['ordinal'] == row['sceneOrdinal'],
              'missing initial frame sample')
        pixels, last, time = 1440*810, 0, -25
        for item in samples:
            check(last < item['ordinal'] <= counts['scenePresents'] and item['pixelFormat'] in (80, 81)
                  and time + 25 <= item['elapsedSeconds'] <= row['elapsedSeconds']
                  and 64 <= item['interiorColors'] <= 4097 and 11664 <= item['interiorLitPixels'] <= pixels
                  and 0 <= item['white'] <= item['nearWhite'] <= item['interiorLitPixels']
                  and 255*item['white']+250*(item['nearWhite']-item['white']) <= item['lumaSum'] <= pixels*255,
                  'invalid frame statistics')
            last, time = item['ordinal'], item['elapsedSeconds']
    if 'cpuSamples' in row:
        cpu = row['cpuSamples']
        check(set(cpu) == {'highest', 'other', 'unknown'} and all(type(v) is int and v >= 0 for v in cpu.values())
              and sum(cpu.values()) == row['samples'] and 0 <= row['dropped']
              and row['samples'] + row['dropped'] <= row['guestBlockVisits']//4096
              and 0 < row['hostThreadNanoseconds'] < (row['elapsedSeconds']+.1)*1e9,
              'invalid graphics CPU observations')
    return counts


def metrics_digest(row):
    lines = f"Score: {row['score']}\nTime: {row['benchmarkSeconds']:.1f} s\nFPS: {row['fps']:.1f}\n"
    return hashlib.sha256(lines.encode('ascii')).hexdigest()


def summarize(summary, execution, work, description, revision, *, times=None):
    """Accept only fields already checked by general_graphics.verify_saved."""
    check('windowFrames' not in summary, 'published comparison requires offscreen presentation')
    process, = execution['processes']
    row = dict(runtimeRevision=revision, elapsedSeconds=execution['elapsedSeconds'],
               sceneBgraSha256=summary['scenePresentations'][summary['sceneOrdinal']-1]['bgraSha256'])
    for src, fields in (
        (summary, 'score fps benchmarkSeconds exitCode inputUnchanged startupVerified verifiedArm64CodePages '
                  'executionSha256 timesSha256 sceneOrdinal'),
        (execution, 'engineSha256 backendSha256 nativeImportsSha256 highQoS'),
        (process, 'presents nativeAllocatorCalls nativeObjCCalls nativeNilArcCalls computePipelines textureViews '
                  'inlineStrongStores inlineComputeDispatches inlineComputeBarriers '
                  'inlineImportCalls nativeResourceCalls nativeStrongStores batchedComputeBindings batchedRenderBindings batchedRenderStates '
                  'batchedAttachmentCalls batchedTextureQueries batchedIndexedDraws batchedInlineBytesCalls '
                  'batchedRenderRanges batchedRangeRecords inlineReallocCalls inlineCallocCalls '
                  'batchedComputeDispatches batchedComputeBarriers reusedBindingChecks directAllocatorCalls inlineAllocatorCalls '
                  'pipelineFailures acceptedLibraries mslRequests mslVersions versionFallbacks')):
        row.update({key: src[key] for key in fields.split() if key in src})
    if 'inlineImportCalls' in process:
        row['totalBatchedDraws'] = process['batchedIndirectDraws']
    row['mslCeiling'] = '2.3'
    if 'metalManifestSha256' in execution:
        row.update(mslCeiling=None, metalManifestSha256=execution['metalManifestSha256'])
        row.update({k: process[k] for k in ('manifestHits', 'manifestMisses', 'diskCacheHits', 'distinctSources')})
    metrics = ''.join(line for line in description.splitlines(keepends=True)
                      if line.startswith(('Score: ', 'Time: ', 'FPS: ')))
    row['metricsSha256'] = hashlib.sha256(metrics.encode('ascii')).hexdigest()
    if 'frameSamples' in summary:
        row['frameSamples'] = []
        for item in summary['frameSamples']:
            scene = summary['scenePresentations'][item['ordinal']-1]
            row['frameSamples'].append(dict(item, pixelFormat=scene['pixelFormat'],
                                            elapsedSeconds=scene['elapsedSeconds']))
    if 'blockProfile' in process:
        profile = process['blockProfile']
        row.update(cpuPlacement=execution['cpuPlacement'], cpuSamples=profile['cpuSamples'],
                   samples=profile['samples'], dropped=profile['dropped'],
                   guestBlockVisits=process['guestBlockVisits'], hostThreadNanoseconds=process['hostThreadNanoseconds'])
    row['timing'] = {k: summary['frameTimes'][k] for k in (
        'timestamps', 'intervals', 'passIndices', 'deltaSum', 'measuredSpan',
        'firstPresentSeconds', 'medianSeconds', 'maxSeconds')}
    row['measured'] = work.copy()
    if 'pixelStatsSha256' in summary:
        row['pixelStatsSha256'] = summary['pixelStatsSha256']
    for key in ('backendBatches', 'gpuTimedBatches', 'gpuNanoseconds', 'backendSeconds'):
        row['measured'][key] = round(summary['finishCounters'][key]-summary['startCounters'][key], 6)
    if times is not None:
        add_pacing(row, times, summary, execution)
    measured(row)
    return row


def verify_public(doc, markdown):
    check(set(doc) == set(MODE) | {'device', 'runs'} and all(doc[k] == v for k, v in MODE.items())
          and doc['device'] == 'NVIDIA GeForce RTX 4060 Laptop GPU' and len(doc['runs']) >= 2, 'wrong test mode')
    check(len({r['executionSha256'] for r in doc['runs']}) == len(doc['runs']), 'duplicate execution')
    lines = markdown.splitlines()
    exact = '### GravityMark with the requested MSL versions'
    cut = lines.index(exact) if exact in lines else len(lines)
    timing_header = '| Revision | HighQoS | First scene present (s) | Median interval (s) | Whole process (s) |'
    timings, scores = [], {None: [], '2.3': []}
    for r in doc['runs']:
        w = measured(r)
        line = (f"| `{r['runtimeRevision'][:7]}` | {r['score']} | {r['fps']:.1f} | {r['benchmarkSeconds']:.1f} | "
                f"{w['loadingPresents']} | {w['scenePresents']} | {w['draws']:,} | {w['dispatches']:,} | "
                f"{w['backendSeconds']:.3f} | {w['gpuNanoseconds']/1e9:.3f} |")
        scores[r['mslCeiling']].append(line)
        if r['mslCeiling'] is None and 'samples' not in r:
            t = r['timing']
            timings.append(f"| `{r['runtimeRevision'][:7]}` | {r.get('highQoS', 'default')} | "
                           f"{t['firstPresentSeconds']:.3f} | {t['medianSeconds']:.3f} | "
                           f"{r['elapsedSeconds']:.3f} |")

    def table(section, header, entries, name):
        if not entries:
            return
        check(section.count(header) == 1, 'missing '+name+' table')
        start = section.index(header) + 2
        end = start + len(entries)
        check(section[start:end] == entries and (end == len(section) or not section[end].startswith('|')),
              'GravityMark '+name+' table differs from the checked summary')

    score_header = ('| Revision | Points | FPS | Seconds | Loading | Scene frames | Draws | Dispatches | '
                    'Backend (s) | GPU (s) |')
    table(lines[:cut], score_header, scores['2.3'], 'MSL 2.3')
    table(lines[cut:], score_header, scores[None], 'score')
    table(lines[cut:], timing_header, timings, 'timing')


if __name__ == '__main__':
    raw = (ROOT/'docs/GravityMark-Runs.json').read_text(encoding='utf-8')
    check(not re.search(r'[@/\\]|(?:password|username|hostname|stdout|cmdline|privateKey|https?)', raw, re.I),
          'review the summary for private fields')
    doc = json.loads(raw)
    verify_public(doc, (ROOT/'docs/Launcher.md').read_text(encoding='utf-8'))
    print('PASS', len(doc['runs']), 'GravityMark Metal runs and documentation table')
