"""Check aggregate same-input GPU replay evidence without any private files."""
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
MODE = dict(schema=2, api='Metal', backend='Vulkan', architecture='arm64', guestNetwork=False,
            device='NVIDIA GeForce RTX 4060 Laptop GPU')
HORIZON, FEATURES, PARTICLES = 'Horizon Detection', 'Feature Matching', 'Particle Physics'
COUNT_KEYS = set('replays identicalReplays dispatches computeBatches buffers identicalBuffers readbacks '
                 'identicalReadbacks peakAllocationBytes oversizedDifferences'.split())
HASHES = ('engineSha256', 'backendSha256', 'nativeImportsSha256', 'reportSha256')
RUN = set(HASHES) | set('version workloads exitCode score reachedResults outcome guestDispatches guestReadbacks '
                         'inheritLinearStorage linearStorageOverrides budgetMiB strictIdentical checks'.split())


def check(ok, message):
    if not ok:
        raise ValueError(message)


def summarize(data, checks, report_sha):
    """Only call after verifying the raw guest report, binary identities and private captures."""
    run, test = data['execution'], data['check']
    worker = run['processes'][1]
    check(run['guestNetwork'] is False and run['backend'] == MODE['backend']
          and worker['architecture'] == MODE['architecture'] and worker['device'] == MODE['device']
          and run['computeReplay']['matches'] == 20 and not run['processes'][0]['computeReplays']
          and len(run['computeReplay']['selectors']) == 3
          and all(re.fullmatch('[a-f0-9]{64}', s) for s in run['computeReplay']['selectors'])
          and sum(s['oversizedDifferences'] for s in checks.values()) == run['replayCapture']['oversized']
          and run['replayCapture']['skipped'] == 0, 'unexpected private replay scope')
    row = {k: run[k] for k in HASHES[:-1]}
    row.update({k: test[k] for k in ('version', 'exitCode', 'score', 'reachedResults', 'outcome')})
    row.update(reportSha256=report_sha, workloads=len(test['stages']), guestDispatches=worker['dispatches'],
               guestReadbacks=worker['hashedBuffers'], budgetMiB=run['computeReplay']['budgetMiB'],
               inheritLinearStorage=worker['inheritLinearStorage'], linearStorageOverrides=worker['linearStorageOverrides'],
               strictIdentical=all(r['status'] == 'identical' for r in worker['computeReplays']), checks=checks)
    # Earlier 6.7.1 runs omitted the inheritance switch. New controls use
    # identical launcher flags for both releases. Retain the original value
    # and require positive evidence that the switch was unused in 6.7.1.
    if test['version'] == '6.7.1' and worker['inheritLinearStorage']:
        row['linearTextures'] = worker['linearTextures']
    if run['computeReplay'].get('compareRecords'):
        row.update(compareRecords=True, highQoS=run.get('highQoS'))
    validate(row)
    return row


def bounded(v, low, high):
    return type(v) is int and low <= v <= high


def check_records(groups, changed, oversized, capacity):
    check(isinstance(groups, list) and len(groups) <= changed, 'invalid record comparison groups')
    previous = None
    total = large = 0
    for group in groups:
        check(type(group) is dict and set(group) == {'bytes', 'widths', 'buffers'}, 'unexpected record fields')
        size, widths, count = group['bytes'], group['widths'], group['buffers']
        check(bounded(size, 1, capacity) and bounded(count, 1, changed), 'invalid record dimensions')
        if widths is None:
            check(size > 256*1024, 'invalid unchecked size')
        else:
            check(isinstance(widths, list) and all(type(w) is int and w in (4, 8, 12, 16, 20, 24, 28, 32, 48, 64)
                  and not size % w and size >= 2*w for w in widths)
                  and widths == sorted(set(widths)), 'invalid record widths')
        key = size, widths is None, widths or []
        check(previous is None or previous < key, 'unordered or duplicate record group')
        previous = key
        total += count
        if size > 4 << 20:
            large += count
    check((total, large) == (changed, oversized), 'record differences disagree with byte comparison')


def validate(row):
    records = 'compareRecords' in row
    if records:
        check(row['compareRecords'] is True and row['highQoS'] in (
            None, 'selected', 'inherited', 'unavailable', 'unconfirmed'), 'invalid diagnostic configuration')
    required = RUN | ({'compareRecords', 'highQoS'} if records else set())
    unused = row['version'] == '6.7.1' and row['inheritLinearStorage'] is True
    if unused:
        required.add('linearTextures')
        check(bounded(row.get('linearTextures'), 0, 0), 'expected no linear textures in 6.7.1')
    check(set(row) == required and all(type(row[k]) is str and re.fullmatch('[a-f0-9]{64}', row[k]) for k in HASHES),
          'unexpected field or digest')
    version = row['version']
    check(version in ('6.7.1', '7.1.2'), 'unsupported application release')
    newer = version == '7.1.2'
    check(row['reachedResults'] is True and row['score'] is None and row['outcome'] == 'workloads-complete-offline'
          and row['exitCode'] == 255 and row['workloads'] == (11 if newer else 8)
          and row['guestReadbacks'] == (1640 if newer else 660) and row['inheritLinearStorage'] is (newer or unused)
          and bounded(row['linearStorageOverrides'], int(newer), int(newer))
          and bounded(row['guestDispatches'], 1, 1000000) and bounded(row['budgetMiB'], 1, 1024),
          'wrong offline workload or run settings')
    groups = row['checks']
    check(set(groups) == {HORIZON, FEATURES, PARTICLES}, 'missing workload')
    for name, stats in groups.items():
        feature, horizon = name == FEATURES, name == HORIZON
        fields = set() if feature else {'finalDimensions'}
        if records:
            fields.add('recordGroups')
        if feature or horizon:
            fields.update(['countRange', 'candidateLayout'])
        check(set(stats) == COUNT_KEYS | fields and all(bounded(stats[k], 0, 1 << 30) for k in COUNT_KEYS),
              'invalid aggregate field')
        launches, buffers, outputs = {
            HORIZON: (10, 13, 2), FEATURES: (299, 62, 5) if newer else (129, 50, 22),
            PARTICLES: (1000 if newer else 200, 4, 1)}[name]
        check(stats['replays'] == 20 and stats['dispatches'] == 20*launches
              and stats['buffers'] == 20*buffers and stats['readbacks'] == 20*outputs
              and 20 <= stats['computeBatches'] <= stats['dispatches']
              and 0 < stats['peakAllocationBytes'] <= row['budgetMiB'] << 20
              and stats['peakAllocationBytes'] % 4 == 0, 'invalid replay coverage')
        mismatches = 20 - stats['identicalReplays']
        changed = stats['buffers'] - stats['identicalBuffers']
        check(0 <= mismatches <= 20 and mismatches <= changed <= mismatches * buffers
              and stats['oversizedDifferences'] <= changed
              and (20-mismatches)*outputs <= stats['identicalReadbacks'] <= 20*outputs, 'inconsistent mismatches')
        if records:
            check_records(stats['recordGroups'], changed, stats['oversizedDifferences'], stats['peakAllocationBytes'])
        if not feature:
            dims = stats['finalDimensions']
            check(len(dims) == (6 if horizon else 1) and all(bounded(i, 1, 1024) for i in dims)
                  and (not horizon or dims[2] == dims[5] == 1 and dims[3]*dims[4] <= 1024), 'unexpected final dimensions')
        if horizon or feature:
            layout, counts = stats['candidateLayout'], stats['countRange']
            keys = {'equalCounts', 'equalActiveMultisets', 'equalTails'} if horizon else {
                'equalLeftFeatures', 'equalRightFeatures', 'equalResolvedPairs'}
            if feature and newer:
                keys.add('equalUnmatched')
            check(set(layout) == keys and all(bounded(n, 20-mismatches, 20) for n in layout.values())
                  and len(counts) == 2 and all(bounded(n, 0, 288120 if horizon else 4000) for n in counts)
                  and counts[0] <= counts[1], 'invalid candidate layout totals')
            if stats['readbacks'] == stats['identicalReadbacks']:
                check(all(n == 20 for n in layout.values()), 'identical bytes with differing layouts')
    check(row['strictIdentical'] is all(s['identicalReplays'] == 20 for s in groups.values())
          and row['guestDispatches'] >= sum(s['dispatches'] for s in groups.values()), 'inconsistent strict result')


def lines(row):
    for name in (HORIZON, FEATURES, PARTICLES):
        s = row['checks'][name]
        yield (f"| {row['version']} | {name} | {s['dispatches']:,} | {s['identicalReplays']}/20 | "
               f"{s['identicalBuffers']:,}/{s['buffers']:,} | {s['identicalReadbacks']}/{s['readbacks']} | "
               f"{s['oversizedDifferences']} |")


def group_lines(row):
    for name in (HORIZON, FEATURES, PARTICLES):
        for group in row['checks'][name]['recordGroups']:
            widths = group['widths']
            label = 'outside window' if widths is None else ', '.join(map(str, widths)) or 'none'
            yield f"| {row['version']} | {name} | {group['bytes']:,} | {group['buffers']} | {label} |"


def verify_public(doc, text):
    check(set(doc) == set(MODE) | {'runs'} and all(type(doc[k]) is type(v) and doc[k] == v for k, v in MODE.items())
          and len(doc['runs']) == 4 and [r['version'] for r in doc['runs']] == ['6.7.1', '7.1.2']*2,
          'wrong replay document')
    runs = doc['runs']
    check(len({r['reportSha256'] for r in runs}) == len(runs), 'duplicate run')
    check(all(len({r[k] for r in runs}) == 1 for k in ('engineSha256', 'backendSha256'))
          and all(r['budgetMiB'] == 1024 for r in runs), 'run configuration changed')
    section = text.split('### Same-input checks on Geekbench Metal\n')
    check(len(section) == 2, 'missing replay section')
    tables = section[1].split('### Command queues and resource lifetime\n')[0].split(
        '### Checking differences by record width\n')
    check(len(tables) == 2, 'missing replay diagnostic table')
    for index, part in enumerate(tables):
        expected = []
        for row in runs[2*index:2*index+2]:
            validate(row)
            check('linearTextures' not in row and ('compareRecords' in row) == bool(index) and (not index or row['highQoS'] == 'selected'),
                  'wrong replay comparison settings')
            expected.extend(lines(row))
        if index:
            for row in runs[2:]:
                expected.extend(group_lines(row))
        actual = [line for line in part.splitlines() if line.startswith(('| 6.7.1 |', '| 7.1.2 |'))]
        check(actual == expected, 'missing or inconsistent replay row')


def check_public():
    doc = json.loads((ROOT/'docs/Compute-Replay.json').read_bytes())
    verify_public(doc, (ROOT/'docs/Launcher.md').read_text(encoding='utf-8'))
    return doc


if __name__ == '__main__':
    doc = check_public()
    checks = sum(g['replays'] for row in doc['runs'] for g in row['checks'].values())
    print('PASS', len(doc['runs']), 'offline reports and', checks, 'same-input replay checks')
