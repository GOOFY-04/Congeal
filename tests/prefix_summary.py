"""Consistency checks for aggregate-only private GPU prefix evidence."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from replay_summary import (FEATURES, HASHES, HORIZON, MODE, PARTICLES, bounded, check,  # noqa: E402
                            lines, validate)

SETTINGS = dict(MODE, schema=1)
KEYS = ('coordinates', 'coordinateExcess', 'candidates', 'candidateExcess', 'selected')


def feature_line(row):
    def label(key):
        lo, hi = row['featureRanges'][key]
        return f'{lo:,}' if lo == hi else f'{lo:,}–{hi:,}'
    values = ' | '.join(label(k) for k in KEYS)
    return f"| {row['summary']['version']} | {values} |"


def validate_run(row):
    check(set(row) == {'summary', 'capture', 'featureRanges'}, 'unexpected prefix fields')
    run = row['summary']
    validate(run)
    check(run.get('compareRecords') is True and run['budgetMiB'] == 1024 and run['highQoS'] == 'selected'
          and run['strictIdentical'] is False, 'unrecognized prefix run')
    checks = run['checks']
    changed = sum(c['buffers'] - c['identicalBuffers'] for c in checks.values())
    cap = row['capture']
    check(set(cap) == {'files', 'bytes', 'duplicates'} and bounded(cap['files'], 2, 4096)
          and bounded(cap['bytes'], cap['files'], min(128 << 20, cap['files']*((256 << 10)+63)))
          and bounded(cap['duplicates'], 0, changed*2)
          and cap['files'] + cap['duplicates'] == changed*2, 'invalid mismatch coverage')
    old = run['version'] == '6.7.1'
    feature = checks[FEATURES]
    for stats in checks.values():
        check(all(group['widths'] is not None for group in stats['recordGroups'])
              and all(value == 20 for value in stats.get('candidateLayout', {}).values()),
              'partial window or inconsistent output associations')
    check(checks[HORIZON]['identicalReadbacks'] == 20 and checks[HORIZON]['identicalBuffers'] == 240
          and feature['identicalReadbacks'] == (380 if old else 100)
          and feature['identicalBuffers'] == (860 if old else 1200)
          and checks[PARTICLES]['identicalReplays'] == 20, 'unexpected readback totals')
    scratch = {group['bytes']: group['buffers'] for group in feature['recordGroups'] if group['widths'] == []}
    wanted = (48000, 96000, 23939040) if old else (29906160, 47810328)
    check(scratch == {size: 20 for size in wanted}, 'different feature scratch layout')
    spans = row['featureRanges']
    check(set(spans) == set(KEYS), 'unrecognized candidate fields')
    for key in KEYS:
        pair = spans[key]
        check(type(pair) is list and len(pair) == 2 and bounded(pair[0], 1, 32768)
              and bounded(pair[1], pair[0], 32768), 'invalid feature range')
        if not key.endswith('Excess'):
            check(pair[0] == pair[1], 'unstable candidate count')
    x, m, k = (spans[key][0] for key in ('coordinates', 'candidates', 'selected'))
    width = 24 if old else 20
    check(k < m <= x and k <= 4000 and (x+spans['coordinateExcess'][1])*8 <= 256*1024
          and (m+spans['candidateExcess'][1])*width <= (96000 if old else 256*1024),
          'out of range candidate layout')


def verify_public(doc, text, *, regression=False):
    check(set(doc) == set(SETTINGS) | {'runs'}
          and all(type(doc[k]) is type(v) and doc[k] == v for k, v in SETTINGS.items()),
          'invalid prefix document')
    entries = doc['runs']
    check(isinstance(entries, list) and len(entries) == 2, 'expected two prefix runs')
    for row in entries:
        validate_run(row)
    a, b = (entry['summary'] for entry in entries)
    check((a['version'], b['version']) == ('6.7.1', '7.1.2') and a['reportSha256'] != b['reportSha256']
          and all(a[k] == b[k] for k in HASHES[:-1]), 'changed configuration or duplicate run')
    check(a['inheritLinearStorage'] is regression, 'incorrect storage inheritance for release pair')
    if regression:
        for run, count, pairs in ((a, 34, 637), (b, 29, 170)):
            stats = run['checks']
            check(stats[HORIZON]['countRange'] == [count, count]
                  and stats[FEATURES]['countRange'] == [pairs, pairs]
                  and stats[PARTICLES]['finalDimensions'] == [128], 'incorrect regression record counts')
    before, separator, rest = text.partition('### Matching feature records across buffers\n')
    check(before and separator, 'missing prefix section')
    observed = [line for line in rest.split('\n### ', 1)[0].splitlines()
                if line.startswith(('| 6.7.1 |', '| 7.1.2 |'))]
    check(observed == [*lines(a), *lines(b), *map(feature_line, entries)], 'incorrect prefix table')


def check_public():
    doc = json.loads((ROOT/'docs/Replay-Prefixes.json').read_bytes())
    verify_public(doc, (ROOT/'docs/Launcher.md').read_text(encoding='utf-8'))
    return doc


def check_regression():
    doc = json.loads((ROOT/'docs/Replay-Regression.json').read_bytes())
    verify_public(doc, (ROOT/'docs/Metal-Workloads.md').read_text(encoding='utf-8'), regression=True)
    return doc


if __name__ == '__main__':
    for doc in (check_public(), check_regression()):
        count = sum(r['capture']['files'] for r in doc['runs'])
        print('PASS aggregate coverage of', count, 'private prefixes from 120 GPU replays')
