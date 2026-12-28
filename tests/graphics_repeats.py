"""Check the published CPU and GPU comparisons and reproduce the medians without a GPU."""
import json
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from graphics_summary import ROOT, check, check_transitions, verify_public  # noqa: E402

# Ordinals count only runs using the requested language versions. Identify
# the series explicitly so appending later experiments cannot change it.
CONTROL = (12, 13, 14)
CANDIDATE = tuple(range(37, 46))
ORDER = ('Pillow', 'Native', 'Worker', 'Native', 'Worker', 'Pillow', 'Worker', 'Pillow', 'Native')
# Three complete blocks. Keep the test order independent of the parallel
# observer samples and pin each condition to the actual recorded binaries.
FACTORS = {
    ('Previous', 'Scalar'): (48, 53, 54),
    ('Current', 'Scalar'): (47, 50, 57),
    ('Previous', 'Multi'): (46, 52, 55),
    ('Current', 'Multi'): (49, 51, 56),
}
INLINE = ('inlineAllocatorCalls', 'inlineImportCalls', 'inlineStrongStores',
          'inlineComputeDispatches', 'inlineComputeBarriers')
HOST = ('engineSha256', 'backendSha256', 'nativeImportsSha256')
COSTS = ('hostThread', 'pack', 'record', 'commit', 'wait', 'drawableReadback', 'validation')


def mode(r):
    if 'validationWorkerFrames' in r['measured']:
        check('pixelStatsSha256' in r, 'missing worker helper')
        return 'Worker'
    return 'Native' if 'pixelStatsSha256' in r else 'Pillow'


def ensure_same(rows, fields):
    for key in fields:
        check(all(r.get(key) and r[key] == rows[0].get(key) for r in rows), 'mixed or missing '+key)


def groups(doc):
    rows = [r for r in doc['runs'] if r['mslCeiling'] is None]
    check(len(rows) >= max(CANDIDATE), 'missing measured runs')
    before, after = ([rows[i-1] for i in ns] for ns in (CONTROL, CANDIDATE))
    all_runs = before + after
    check(all(r['highQoS'] == 'selected' and 'samples' not in r
              and r['measured']['gpuTimedBatches'] == r['measured']['backendBatches']
              and r['measured']['scenePresents'] > 1 for r in all_runs), 'inconsistent capture settings')
    ensure_same(before, HOST)
    ensure_same(after, (*HOST, 'runtimeRevision'))
    check(all(mode(r) == 'Pillow' for r in before) and tuple(map(mode, after)) == ORDER,
          'wrong observer order')
    ensure_same([r for r in after if mode(r) != 'Pillow'], ('pixelStatsSha256',))
    for r in after:
        w = r['measured']
        check(0 < w['multiDrawIndirectCalls'] < w['multiDrawIndirectDraws']
              and 0 < w['compactIndirectRecordsSaved'] <= w['batchedIndirectDraws']
              and r['inlineImportCalls'] and r['inlineAllocatorCalls'] and r['inlineStrongStores'],
              'missing translation or draw coverage')
    return {'Baseline': before, **{label: [r for r in after if mode(r) == label] for label in ORDER[:3]}}


def steady(w, name):
    key = name + 'Nanoseconds'
    first = 'firstFrame' + key[0].upper() + key[1:]
    check(0 <= w.get(first, -1) <= w.get(key, -1) and w['scenePresents'] > 1, 'missing '+key)
    return (w[key]-w[first])/(w['scenePresents']-1)/1e6


def controls(doc, groups):
    rows = [r for r in doc['runs'] if r['mslCeiling'] is None]
    numbers = sorted(i for ns in FACTORS.values() for i in ns)
    check(numbers == list(range(46, 58)) and len(rows) >= numbers[-1], 'missing factor runs')
    sets = {label: [rows[i-1] for i in ns] for label, ns in FACTORS.items()}
    base, current = groups['Baseline'][0], groups['Native'][0]
    extra = [rows[i-1] for i in numbers]
    ensure_same([current, *extra], ('nativeImportsSha256', 'pixelStatsSha256', 'runtimeRevision'))
    scalar = sets['Previous', 'Scalar'][0]['backendSha256']
    check(scalar != current['backendSha256'] and base['engineSha256'] != current['engineSha256'],
          'expected two ARM64 engines and two Vulkan backends')
    for (engine, draw), group in sets.items():
        new, multi = engine == 'Current', draw == 'Multi'
        for r in group:
            w = r['measured']
            check(mode(r) == 'Native' and 'samples' not in r
                  and w['gpuTimedBatches'] == w['backendBatches'] and w['scenePresents'] > 1,
                  'inconsistent factor capture settings')
            check(r['engineSha256'] == (current if new else base)['engineSha256']
                  and r['backendSha256'] == (current['backendSha256'] if multi else scalar),
                  'wrong factor binary')
            check(all(r[k] > 0 if new else r[k] == 0 for k in INLINE),
                  'unexpected inline imports')
            calls, draws = w['multiDrawIndirectCalls'], w['multiDrawIndirectDraws']
            check(0 < w['compactIndirectRecordsSaved'] <= w['batchedIndirectDraws']
                  and (0 < calls < draws <= w['indirectDraws'] if multi else calls == draws == 0),
                  'unexpected multi-draw coverage')
    return sets


def factor_lines(sets):
    for (engine, draw), runs in sets.items():
        scores = [r['score'] for r in runs]
        fps = median(r['fps'] for r in runs)
        work = [r['measured'] for r in runs]
        times = [median(steady(w, key) for w in work) for key in ('hostThread', 'record', 'wait')]
        gpu = median(steady(w, 'gpu') for w in work)
        yield (f'| {engine} | {draw} | {", ".join(map(str, scores))} | {median(scores)} | {fps:.1f} | '
               + ' | '.join(f'{v:.3f}' for v in [*times, gpu]) + ' |')


def matched(doc, sets, batches=None):
    """Four adjacent before / after pairs with the starting role balanced."""
    exact = [r for r in doc['runs'] if r['mslCeiling'] is None]
    start = 91 if batches else 58
    check(len(exact) >= start+7, 'missing matched runs')
    labels = ('Start', 'Final') if batches else ('Original', 'Optimized')
    anchors = (sets['Baseline'][-1], batches['Compact'][0] if batches else sets['Pillow'][0])
    offsets = ((0, 3, 5, 6), (1, 2, 4, 7))
    matched = {}
    for key, anchor, positions in zip(labels, anchors, offsets, strict=True):
        runs = matched[key] = [exact[start-1+i] for i in positions]
        ensure_same([anchor, *runs], (*HOST, 'runtimeRevision'))
        for r in runs:
            check_transitions(r)
        check(all(mode(r) == 'Pillow' and 'samples' not in r and r['hostThreadNanoseconds'] > 0
                  and (all(r.get(k, 0) > 0 for k in INLINE) if key == labels[1] else 'inlineImportCalls' not in r)
                  and 1 < r['measured']['distinctFrames'] <= r['measured']['scenePresents']
                  and r['measured']['gpuTimedBatches'] == r['measured']['backendBatches'] > 0
                  for r in runs), 'wrong paired run conditions')
    return matched


def matched_lines(groups, prefix=''):
    for name, runs in groups.items():
        scores = [r['score'] for r in runs]
        fps = median(r['fps'] for r in runs)
        first = median(r['timing']['firstPresentSeconds'] for r in runs)
        thread = median(r['hostThreadNanoseconds']/1e9 for r in runs)
        total = median(r['elapsedSeconds'] for r in runs)
        yield (f'| {name} | {", ".join(map(str, scores))} | {median(scores):g} | {fps:.2f} | '
               f'{first:.3f} | {thread:.2f} | {total:.2f} |')
    before, after = groups.values()
    for key, unit in (('score', 'Score'), ('hostThreadNanoseconds', 'Main thread CPU')):
        changes = [100*(b[key]/a[key]-1) for a, b in zip(before, after, strict=True)]
        yield (f'| {prefix}{unit} | ' + ' | '.join(f'{delta:+.1f}%' for delta in changes)
               + f' | {median(changes):+.1f}% |')


def later(doc, sets):
    """Repeat each observer once at every position with host counters enabled."""
    exact = [r for r in doc['runs'] if r['mslCeiling'] is None]
    check(len(exact) >= 74, 'missing repeated validation series')
    runs = exact[65:74]
    expected = ('Native', 'Worker', 'Pillow', 'Worker', 'Pillow', 'Native', 'Pillow', 'Native', 'Worker')
    check(tuple(map(mode, runs)) == expected and not any('samples' in r for r in runs),
          'wrong repeated observer order')
    ensure_same([sets['Pillow'][0], *runs], (*HOST, 'runtimeRevision'))
    ensure_same([sets['Native'][0], *[r for r in runs if mode(r) != 'Pillow']], ('pixelStatsSha256',))
    return {name: [r for r in runs if mode(r) == name] for name in ORDER[:3]}


def later_lines(sets):
    for name, runs in sets.items():
        scores = [r['score'] for r in runs]
        fps = median(r['fps'] for r in runs)
        times = [median(steady(r['measured'], key) for r in runs) for key in (*COSTS, 'gpu')]
        yield (f'| {name} | {", ".join(map(str, scores))} | {median(scores)} | {fps:.1f} | '
               + ' | '.join(f'{v:.3f}' for v in times) + ' |')


def worker_coverage(r):
    w = r['measured']
    return (mode(r) == 'Worker' and 'samples' not in r
            and w['validationWorkerFrames'] == w['scenePresents']-1 > 0
            and w['backendBatches'] == w['gpuTimedBatches']
            and 0 < w['multiDrawIndirectCalls'] < w['multiDrawIndirectDraws'] <= w['indirectDraws']
            and 0 < w['compactIndirectRecordsSaved'] <= w['batchedIndirectDraws'])


def engine_pairs(doc, sets):
    """Alternate engine order with exactly the same hot bridge and worker."""
    exact = [r for r in doc['runs'] if r['mslCeiling'] is None]
    check(len(exact) >= 82, 'missing engine pairs')
    anchor = sets['Worker'][0]
    runs = exact[74:82]
    ensure_same([anchor, *runs], ('backendSha256', 'nativeImportsSha256', 'pixelStatsSha256',
                                  'runtimeRevision', 'metalManifestSha256', 'highQoS'))
    builds = {'Previous': (75, 78, 80, 81), 'Current': (76, 77, 79, 82)}
    grouped = {key: [exact[i-1] for i in ns] for key, ns in builds.items()}
    for key, rows in grouped.items():
        current = key == 'Current'
        expected = anchor if current else sets['Baseline'][0]
        ensure_same([expected, *rows], ('engineSha256',))
        for r in rows:
            check(worker_coverage(r), 'wrong engine pair conditions')
            check(all(r[k] > 0 if current else r[k] == 0 for k in INLINE),
                  'unexpected engine pair imports')
    return grouped


def engine_lines(series):
    for label, rows in series.items():
        scores = [r['score'] for r in rows]
        fps = median(r['fps'] for r in rows)
        first = median(r['timing']['firstPresentSeconds'] for r in rows)
        times = [median(steady(r['measured'], k) for r in rows) for k in ('hostThread', 'record', 'wait', 'gpu')]
        yield (f'| {label} | {", ".join(map(str, scores))} | {median(scores):g} | {fps:.2f} | {first:.3f} | '
               + ' | '.join(f'{v:.3f}' for v in times) + ' |')
    previous, current = series.values()
    for title, get in (('Engine score', lambda r: r['score']),
                       ('CPU per frame', lambda r: steady(r['measured'], 'hostThread'))):
        changes = [100*(get(b)/get(a)-1) for a, b in zip(previous, current, strict=True)]
        yield ('| ' + title + ' | ' + ' | '.join(f'{delta:+.1f}%' for delta in changes)
               + f' | {median(changes):+.1f}% |')


def batch_pairs(doc, sets):
    """Repeat the preceding runtime against the new engine and encoder together."""
    exact = [r for r in doc['runs'] if r['mslCeiling'] is None]
    check(len(exact) >= 90, 'missing batch pairs')
    anchor = sets['Worker'][0]
    ensure_same([anchor, *exact[82:90]], ('backendSha256', 'pixelStatsSha256',
                                         'metalManifestSha256', 'highQoS'))
    runs = {'Control': (83, 86, 88, 89), 'Compact': (84, 85, 87, 90)}
    grouped = {key: [exact[i-1] for i in ns] for key, ns in runs.items()}
    before, after = grouped.values()
    ensure_same([anchor, *before], HOST)
    for group, revision in zip((before, after), ('57a6570', '4729847'), strict=True):
        ensure_same(group, (*HOST, 'runtimeRevision'))
        check(group[0]['runtimeRevision'].startswith(revision), 'wrong batch revision')
        for r in group:
            w = r['measured']
            check(worker_coverage(r) and w['distinctFrames'] == w['scenePresents']
                  and all(r.get(k, 0) > 0 for k in INLINE)
                  and all(w.get(name, 0) > 0 for name in ('batchedRenderBindings', 'batchedComputeBindings',
                                                           'batchedComputeDispatches', 'batchedComputeBarriers')),
                  'wrong batch pair conditions')
    check(all(before[0][k] != after[0][k] for k in ('engineSha256', 'nativeImportsSha256')),
          'expected new engine and bridge')
    check(after[0]['engineSha256'] == '391a17022b699b2bf5892f6667a6d55ec334bdd1c8f2ac48e93aee66419163fc'
          and after[0]['nativeImportsSha256'] == '32b93ed87599e7e8461ead06bd4d58ba52803968af7ccbcb97543b06539c864c',
          'unexpected compact binaries')
    return grouped


def submission_ms(r):
    return sum(steady(r['measured'], k) for k in ('pack', 'record', 'commit'))


def batch_lines(series):
    for name, rows in series.items():
        scores = [r['score'] for r in rows]
        fps = median(r['fps'] for r in rows)
        cpu = median(steady(r['measured'], 'hostThread') for r in rows)
        submit = median(map(submission_ms, rows))
        wait, gpu = (median(steady(r['measured'], k) for r in rows) for k in ('wait', 'gpu'))
        yield (f'| {name} | {", ".join(map(str, scores))} | {median(scores):g} | {fps:.2f} | '
               f'{cpu:.3f} | {submit:.3f} | {wait:.3f} | {gpu:.3f} |')
    before, after = series.values()
    for title, get in (('Batch score', lambda r: r['score']),
                       ('Batch main CPU', lambda r: steady(r['measured'], 'hostThread')),
                       ('Batch submission', submission_ms)):
        changes = [100*(get(b)/get(a)-1) for a, b in zip(before, after, strict=True)]
        yield ('| ' + title + ' | ' + ' | '.join(f'{delta:+.1f}%' for delta in changes)
               + f' | {median(changes):+.1f}% |')


def combined_worker(repeats, engines):
    """All worker trials using the optimized build across two experiments."""
    runs = repeats['Worker'] + engines['Current']
    ensure_same(runs, (*HOST, 'metalManifestSha256', 'runtimeRevision', 'pixelStatsSha256'))
    check(all(r['measured']['distinctFrames'] == r['measured']['scenePresents']
              and r['measured']['validationWorkerFrames'] == r['measured']['scenePresents']-1
              and r['measured']['gpuTimedBatches'] == r['measured']['backendBatches']
              and r['measured']['multiDrawIndirectCalls'] > 0 and r['inlineImportCalls'] > 0
              for r in runs), 'incomplete worker comparison')
    scores = [r['score'] for r in runs]
    fps = median(r['fps'] for r in runs)
    first = median(r['timing']['firstPresentSeconds'] for r in runs)
    submit = median(map(submission_ms, runs))
    main, wait = (median(steady(r['measured'], k) for r in runs) for k in ('hostThread', 'wait'))
    p99 = median(r['pacing']['p99Us'] for r in runs)/1000
    longest = max(r['pacing']['maxUs'] for r in runs)/1000
    yield (f'| {", ".join(map(str, scores))} | {median(scores)} | {fps:.1f} | {first:.3f} | '
           f'{main:.3f} | {submit:.3f} | {wait:.3f} | {p99:.2f} | {longest:.2f} |')
    totals = [sum(r['measured'][key] for r in runs)
              for key in ('scenePresents', 'gpuTimedBatches', 'indirectDraws',
                          'multiDrawIndirectDraws', 'multiDrawIndirectCalls')]
    yield '| ' + ' | '.join(f'{v:,}' for v in totals) + ' |'


def pacing_lines(sets, factors, paired, repeats, engines, batches, final):
    conditions = dict(sets)
    conditions.update({' / '.join(key): group for key, group in factors.items()})
    conditions.update(paired)
    conditions.update({'Repeat / '+k: v for k, v in repeats.items()})
    conditions.update({'Engine / '+k: v for k, v in engines.items()})
    conditions.update({'Batch / '+k: v for k, v in batches.items()})
    conditions.update(final)
    for label, group in conditions.items():
        spans = [r['pacing'] for r in group]
        p95, p99 = (median(s[k] for s in spans)/1000 for k in ('p95Us', 'p99Us'))
        longest = max(s['maxUs'] for s in spans)/1000
        slow, stalls = (sum(s[k] for s in spans) for k in ('atLeast250ms', 'atLeast1s'))
        yield f'| {label} | {p95:.2f} | {p99:.2f} | {longest:.2f} | {slow} | {stalls} |'


def gpu_lines(doc):
    """Four build comparisons, one repeat and an isolated scheduling comparison."""
    exact = [r for r in doc['runs'] if r['mslCeiling'] is None]
    check(len(exact) >= 120, 'missing Vulkan presentation trials')
    runs = exact[98:120]
    ensure_same(runs, ('engineSha256', 'nativeImportsSha256', 'metalManifestSha256',
                       'pixelStatsSha256', 'highQoS', 'cpuPlacement', 'computePipelines'))
    ensure_same([runs[i] for i in (0, 3, 5, 6, 10, 13, 15, 16)], ('backendSha256', 'runtimeRevision'))
    ensure_same([runs[i] for i in (1, 2, 4, 7)], ('backendSha256',))
    ensure_same([runs[i] for i in (8, 9, 11, 12)], ('backendSha256', 'runtimeRevision'))
    ensure_same([runs[i] for i in (8, 14)], ('backendSha256',))
    ensure_same([runs[i] for i in (14, 17, 18, 19, 20, 21)], ('backendSha256', 'runtimeRevision'))
    check(len({runs[i]['backendSha256'] for i in (0, 1, 8)}) == 3
          and len({runs[i]['runtimeRevision'] for i in (0, 1, 4, 8, 14)}) == 5,
          'missing distinct Vulkan or scheduler builds')
    for field in ('executionSha256', 'timesSha256'):
        check(len({r[field] for r in exact[:120]}) == 120, 'duplicate '+field)
    check(all(worker_coverage(r) and r['highQoS'] == 'selected'
              and r['cpuPlacement'] == dict(requested=True, status='selected', selected=16)
              and r['timing']['passIndices'] == list(range(6))
              and r['measured']['distinctFrames'] == r['measured']['scenePresents'] for r in runs),
          'incomplete Vulkan presentation trials')
    for label, indices, copy in (('First control', (0, 3), None), ('Worker copy', (1, 2), 'Worker'),
                                 ('Second control', (5, 6), None), ('Inline copy', (4, 7), 'Inline'),
                                 ('Core feature repeat', (8, 9), 'Inline'), ('Third control', (10, 13), None),
                                 ('Core feature paired', (11, 12), 'Inline'),
                                 ('Fourth control', (15, 16), None), ('FIFO copy', (14, 17), 'Inline'),
                                 ('Same build, synchronous', (18, 21), None),
                                 ('Same build, overlap', (19, 20), 'Inline')):
        pair = [runs[i] for i in indices]
        ensure_same(pair, ('runtimeRevision',))
        for r in pair:
            w = r['measured']
            if copy:
                check(w.get(f'readback{copy}Frames') == w.get('deferredCommands') == w['scenePresents'] - 1,
                      'missing drawable or completion')
                if copy == 'Inline':
                    check(0 < w['readbackAfterSubmitFrames'] == w['readbackInlineFrames'] - 1,
                          'unexpected count of copies following a submission')
            else:
                check('readbackWaitNanoseconds' not in w and 'deferredCommands' not in w,
                      'expected synchronous drawable readback')
        values = [median(steady(r['measured'], key) for r in pair)
                  for key in ('gpu', 'record', 'wait', 'drawableReadback')]
        p99 = median(r['pacing']['p99Us'] for r in pair) / 1000
        scores = [r['score'] for r in pair]
        fps = median(r['fps'] for r in pair)
        yield (f"| {label} | `{pair[0]['runtimeRevision'][:7]}` | {scores[0]}, {scores[1]} | "
               f"{median(scores):.1f} | {fps:.2f} | " + ' | '.join(f'{v:.3f}' for v in values)
               + f' | {p99:.2f} |')


def lines(doc):
    sets = groups(doc)
    for label, rows in sets.items():
        scores = [r['score'] for r in rows]
        fps = median(r['fps'] for r in rows)
        first = median(r['timing']['firstPresentSeconds'] for r in rows)
        interval = median(r['timing']['medianSeconds'] for r in rows)*1000
        yield (f'| {label} | {", ".join(map(str, scores))} | {median(scores)} | '
               f'{fps:.1f} | {first:.3f} | {interval:.2f} |')
    for label, rows in sets.items():
        if label == 'Baseline':
            continue  # The old observer had no per-phase counters.
        values = [median(steady(r['measured'], key) for r in rows) for key in COSTS]
        yield '| ' + label + ' | ' + ' | '.join(f'{v:.3f}' for v in values) + ' |'
    factors = controls(doc, sets)
    yield from factor_lines(factors)
    paired = matched(doc, sets)
    repeats = later(doc, sets)
    engines = engine_pairs(doc, sets)
    batches = batch_pairs(doc, sets)
    final = matched(doc, sets, batches)
    sources = (sets, factors, paired, repeats, engines, batches, final)
    all_runs = [r for source in sources for runs in source.values() for r in runs]
    ensure_same(all_runs, ('metalManifestSha256', 'highQoS', 'cpuPlacement', 'computePipelines'))
    check(all_runs[0]['cpuPlacement'] == dict(requested=True, status='selected', selected=16),
          'changed performance core policy')
    for field in ('executionSha256', 'timesSha256'):
        check(len({r[field] for r in all_runs}) == len(all_runs), 'duplicate '+field)
    yield from matched_lines(paired)
    yield from later_lines(repeats)
    yield from engine_lines(engines)
    yield from combined_worker(repeats, engines)
    yield from batch_lines(batches)
    yield from matched_lines(final, prefix="Final / ")
    yield from pacing_lines(*sources)
    yield from gpu_lines(doc)


def verify_tables(doc, text):
    published = text.splitlines()
    for line in lines(doc):
        check(published.count(line) == 1, 'comparison differs from the public runs: '+line)


if __name__ == '__main__':
    data = json.loads((ROOT/'docs/GravityMark-Runs.json').read_bytes())
    report = (ROOT/'docs/Launcher.md').read_text(encoding='utf-8')
    verify_public(data, report)
    verify_tables(data, report)
    print(*lines(data), sep='\n')
    print('PASS matched GravityMark observers and ARM64 / Vulkan controls')
