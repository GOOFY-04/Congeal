"""Check the structure and selection of optional GPU replay diagnostics."""
import math
import re
from collections import Counter

from compute_replay import CHUNK, DEFAULT_MIB, MAX_BUFFERS, MAX_RECORD_WINDOW, budget, prefix_length, selectors
from readback import WIDTHS
from image import require


def _digest(value):
    return isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value)


def _positive(value):
    return type(value) is int and value > 0


def _check_buffer(row, records, prefixes):
    required = {'storage', 'bytes', 'inputSha256', 'originalSha256', 'replaySha256'}
    require(isinstance(row, dict) and required <= row.keys() and _positive(row['bytes'])
            and row['storage'] in ('shared', 'managed', 'private', 'staging')
            and all(_digest(row[k]) for k in ('inputSha256', 'originalSha256', 'replaySha256')),
            'invalid replay buffer')
    changed = row['originalSha256'] != row['replaySha256']
    if changed:
        required.update(('firstDifference', 'lastDifference'))
        first, last = row.get('firstDifference'), row.get('lastDifference')
        require(type(first) is type(last) is int and 0 <= first <= last < row['bytes'],
                'invalid changed replay range')
        if records:
            required.add('permutationWidths')
            widths = row.get('permutationWidths')
            if last < MAX_RECORD_WINDOW:
                if prefixes:
                    names = ('originalPrefixSha256', 'replayPrefixSha256')
                    required.update(names)
                    require(all(_digest(row.get(k)) for k in names) and row[names[0]] != row[names[1]],
                            'invalid prefix digests')
                    if prefix_length(row['bytes'], last) == row['bytes']:
                        require(row[names[0]] == row['originalSha256'] and row[names[1]] == row['replaySha256'],
                                'inconsistent complete prefix')
                valid = [w for w in WIDTHS if not row['bytes'] % w and first // w < last // w]
                require(isinstance(widths, list) and all(type(w) is int and w in valid for w in widths)
                        and sorted(set(widths)) == widths, 'invalid replay permutation widths')
            else:
                require(widths is None, 'unchecked replay permutation')
    require(row.keys() == required, 'unexpected replay buffer field')
    return int(changed)


def _validate(row, launch, limit, records, prefixes):
    fields = {'submission', 'selectors', 'status'}
    if row['status'] == 'skipped':
        require(row.keys() == fields | {'reason'} and row['reason'] in (
            'unsupported-op', 'no-dispatch', 'no-buffers', 'buffer-limit',
            'heap-alias', 'unknown-buffer', 'byte-limit'), 'invalid replay skip')
        return
    require(launch and row.keys() == fields | {'differingBuffers', 'buffers', 'allocationBytes',
            'computeBatches', 'copyBatches', 'diagnosticSeconds'}, 'incomplete replay record')
    buffers = row['buffers']
    require(isinstance(buffers, list) and 0 < len(buffers) <= MAX_BUFFERS, 'invalid replay buffers')
    differences = sum(_check_buffer(b, records, prefixes) for b in buffers)
    require(type(row['differingBuffers']) is int and row['differingBuffers'] == differences
            and row['status'] == ('different' if differences else 'identical'), 'inconsistent replay comparison')
    seconds = row['diagnosticSeconds']
    require(type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0
            and _positive(row['allocationBytes']) and sum(b['bytes'] for b in buffers)
            <= row['allocationBytes'] <= limit and row['allocationBytes'] % 4 == 0,
            'invalid replay resources')
    chunks = sum((b['bytes'] + CHUNK - 1)//CHUNK for b in buffers)
    require(_positive(row['computeBatches']) and row['computeBatches'] <= launch['count']
            and _positive(row['copyBatches']) and row['copyBatches'] == 1 + 2*chunks,
            'invalid replay batch counts')


def verify_replays(execution, *, strict=False):
    """Check each per-process selector independently, including empty parent processes."""
    processes = execution['processes']
    prefixes = 'replayPrefixCapture' in execution
    if 'computeReplay' not in execution:
        require(not strict and not prefixes and 'replayCapture' not in execution
                and all('computeReplays' not in p for p in processes),
                'missing compute replay configuration')
        return
    config = execution['computeReplay']
    require(isinstance(config, dict) and config.keys() in (
        {'selectors', 'matches'}, {'selectors', 'matches', 'budgetMiB'},
        {'selectors', 'matches', 'budgetMiB', 'compareRecords'})
        and isinstance(config['selectors'], list) and config['selectors'], 'invalid replay configuration')
    records = 'compareRecords' in config
    require(not prefixes or records, 'missing replay record mode')
    require(not records or config['compareRecords'] is True, 'invalid replay records setting')
    keys, matches = config['selectors'], config['matches']
    limit = budget(config.get('budgetMiB', DEFAULT_MIB))
    require(selectors([str(value) for value in keys], matches) == keys, 'invalid replay selector types')
    require(not strict or processes, 'missing replay processes')
    totals = Counter()
    for proc in processes:
        require(proc.get('dispatchDigestsTruncated') is False and isinstance(proc.get('computeReplays'), list),
                'missing replay or truncated dispatch log')
        launches = {d['submission']: d for d in proc['dispatchDigests']}
        require(len(launches) == len(proc['dispatchDigests']) and list(launches) == sorted(launches)
                and all(_positive(n) and n <= proc['submissions'] for n in launches), 'invalid replay launch log')
        expected = {key: [key] for key in keys if type(key) is int and key <= proc['submissions']}
        for key in keys:
            if type(key) is str:
                hits = [n for n, d in launches.items() if d['functionSha256'] == key]
                for n in hits[:matches]:
                    expected.setdefault(n, []).append(key)
        rows = proc['computeReplays']
        require(len(expected) == len(rows), 'unexpected replay count')
        for (n, selected), row in zip(sorted(expected.items()), rows, strict=True):
            require(_positive(row['submission']) and row['submission'] == n and row['selectors'] == selected
                    and all(type(a) is type(b) for a, b in zip(row['selectors'], selected)), 'wrong replay selection')
            _validate(row, launches.get(n), limit, records, prefixes)
            totals.update(selected)
            require(not strict or row['status'] == 'identical', 'non-identical or skipped compute replay')
    for field in ('replayCapture', 'replayPrefixCapture'):
        if field not in execution:
            continue
        from readback import CAPTURE_BYTES, CAPTURE_FILES, LIMIT
        capture = execution[field]
        require(isinstance(capture, dict) and capture.keys() == {'files', 'bytes', 'duplicates', 'oversized',
                'skipped', 'maxBufferBytes', 'maxFiles', 'maxBytes'}
                and all(type(v) is int and v >= 0 for v in capture.values())
                and capture['maxBytes'] == CAPTURE_BYTES and capture['bytes'] <= CAPTURE_BYTES
                and capture['maxFiles'] == CAPTURE_FILES and capture['files'] <= CAPTURE_FILES
                and capture['maxBufferBytes'] == LIMIT, 'invalid replay capture counters')
        changed = [b for p in processes for row in p['computeReplays'] for b in row.get('buffers', ())
                   if 'firstDifference' in b]
        if field == 'replayPrefixCapture':
            items = [(prefix_length(b['bytes'], b['lastDifference']), b[k])
                     for b in changed if b['lastDifference'] < MAX_RECORD_WINDOW
                     for k in ('originalPrefixSha256', 'replayPrefixSha256')]
        else:
            items = [(b['bytes'], b['replaySha256']) for b in changed]
        require(capture['oversized'] == sum(size > LIMIT for size, _ in items)
                and sum(capture[k] for k in ('files', 'duplicates', 'oversized', 'skipped')) == len(items),
                'inconsistent replay capture counts')
        if capture['skipped'] == 0:
            lengths = {digest: size for size, digest in items if size <= LIMIT}
            require(all(size > LIMIT or lengths[digest] == size for size, digest in items),
                    'inconsistent replay digest lengths')
            require(capture['files'] == len(lengths) and capture['bytes'] == sum(lengths.values()),
                    'inconsistent replay file totals')
    require(not strict or all(totals[key] >= (matches if type(key) is str else 1) for key in keys),
            'requested compute replay missing')
