"""Check the published CPU comparison and reproduce the medians without a GPU."""
import json
from pathlib import Path
from statistics import median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from graphics_summary import ROOT, check, verify_public  # noqa: E402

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


def matched(doc, sets):
    """Four adjacent before / after pairs with the starting role balanced."""
    exact = [r for r in doc['runs'] if r['mslCeiling'] is None]
    check(len(exact) >= 65, 'missing matched runs')
    indices = {'Original': (58, 61, 63, 64), 'Optimized': (59, 60, 62, 65)}
    builds = {'Original': sets['Baseline'][-1], 'Optimized': sets['Pillow'][0]}
    matched = {key: [exact[i-1] for i in ns] for key, ns in indices.items()}
    for key, runs in matched.items():
        ensure_same([builds[key], *runs], (*HOST, 'runtimeRevision'))
        check(all(mode(r) == 'Pillow' and 'samples' not in r and r['hostThreadNanoseconds'] > 0
                  and ('inlineImportCalls' in r) == (key == 'Optimized')
                  and r['measured']['scenePresents'] > 1 for r in runs), 'wrong paired run conditions')
    return matched


def matched_lines(groups):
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
        yield (f'| {unit} | ' + ' | '.join(f'{delta:+.1f}%' for delta in changes)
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
            w = r['measured']
            check(mode(r) == 'Worker' and 'samples' not in r
                  and w['validationWorkerFrames'] == w['scenePresents']-1 > 0
                  and w['backendBatches'] == w['gpuTimedBatches']
                  and 0 < w['multiDrawIndirectCalls'] < w['multiDrawIndirectDraws'] <= w['indirectDraws']
                  and 0 < w['compactIndirectRecordsSaved'] <= w['batchedIndirectDraws'],
                  'wrong engine pair conditions')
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
    submit = median(sum(steady(r['measured'], key) for key in ('pack', 'record', 'commit'))
                    for r in runs)
    main, wait = (median(steady(r['measured'], k) for r in runs) for k in ('hostThread', 'wait'))
    p99 = median(r['pacing']['p99Us'] for r in runs)/1000
    longest = max(r['pacing']['maxUs'] for r in runs)/1000
    yield (f'| {", ".join(map(str, scores))} | {median(scores)} | {fps:.1f} | {first:.3f} | '
           f'{main:.3f} | {submit:.3f} | {wait:.3f} | {p99:.2f} | {longest:.2f} |')
    totals = [sum(r['measured'][key] for r in runs)
              for key in ('scenePresents', 'gpuTimedBatches', 'indirectDraws',
                          'multiDrawIndirectDraws', 'multiDrawIndirectCalls')]
    yield '| ' + ' | '.join(f'{v:,}' for v in totals) + ' |'


def pacing_lines(sets, factors, paired, repeats, engines):
    conditions = dict(sets)
    conditions.update({' / '.join(key): group for key, group in factors.items()})
    conditions.update(paired)
    conditions.update({'Repeat / '+k: v for k, v in repeats.items()})
    conditions.update({'Engine / '+k: v for k, v in engines.items()})
    for label, group in conditions.items():
        spans = [r['pacing'] for r in group]
        p95, p99 = (median(s[k] for s in spans)/1000 for k in ('p95Us', 'p99Us'))
        longest = max(s['maxUs'] for s in spans)/1000
        slow, stalls = (sum(s[k] for s in spans) for k in ('atLeast250ms', 'atLeast1s'))
        yield f'| {label} | {p95:.2f} | {p99:.2f} | {longest:.2f} | {slow} | {stalls} |'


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
    all_runs = [r for source in (sets, factors, paired, repeats, engines) for runs in source.values() for r in runs]
    ensure_same(all_runs, ('metalManifestSha256', 'highQoS', 'cpuPlacement', 'computePipelines'))
    check(all_runs[0]['cpuPlacement'] == dict(requested=True, status='selected', selected=16),
          'changed performance core policy')
    for field in ('executionSha256', 'timesSha256'):
        check(len({r[field] for r in all_runs}) == len(all_runs), 'duplicate '+field)
    yield from matched_lines(paired)
    yield from later_lines(repeats)
    yield from engine_lines(engines)
    yield from combined_worker(repeats, engines)
    yield from pacing_lines(sets, factors, paired, repeats, engines)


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
