"""Read the stock GravityMark 1.89 output without constructing a score from frame counts."""

import math
import re
from statistics import median


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def result_lines(stdout):
    """Retain only accepted benchmark messages and exact guest metric strings."""
    metrics = result_from_log(stdout)
    pattern = re.compile(
        r'Starting 1920x1080 Metal Benchmark|Count: 1|Benchmark Finished|GravityMark 1\.89 Done|'
        r'API: Metal|Platform: macOS|Resolution: 1920x1080|Antialiasing: Temporal|Asteroids: 1,000,000|'
        r'Score: \d+|Time: \d+\.\d+ s|FPS: \d+\.\d+', re.ASCII)
    clean = []
    for line in stdout[stdout.index('Starting 1920x1080 Metal Benchmark'):].splitlines():
        body = re.sub(r'^M:\s*[\d:.]+(?: (?:us|ms|s))?:\s*', '', line.strip())
        if pattern.fullmatch(body):
            clean.append(body)
            if body == 'GravityMark 1.89 Done':
                break
    result = '\n'.join(clean) + '\n'
    check(result_from_log(result) == metrics, 'incomplete benchmark messages')
    return result


def result_from_log(stdout):
    """Return only values printed by the application during one complete pass."""
    return _result_from_log(stdout, 'Metal', 'macOS')


def windows_result(stdout):
    """Read a full native Vulkan pass without allowing it as Metal evidence."""
    return _result_from_log(stdout, 'Vulkan', 'Windows')


def _result_from_log(stdout, api, platform):
    start = f'Starting 1920x1080 {api} Benchmark'
    check(stdout.count(start) == 1, 'missing or repeated benchmark start')
    lines = stdout.split(start)[1].splitlines()
    # Only match an entire message body. A later error mentioning "Score"
    # or a progress overlay must not be mistaken for a result.
    lines = [re.sub(r'^M:\s*[\d:.]+(?: (?:us|ms|s))?:\s*', '', line.strip()) for line in lines]
    check(not any('Benchmark Canceled' in line for line in lines), 'benchmark canceled')
    check(lines.count('Benchmark Finished') == 1 and lines.count('GravityMark 1.89 Done') == 1,
          'missing or repeated completion message')
    check([line for line in lines if line.startswith('Count:')] == ['Count: 1'],
          'expected one benchmark pass')
    check('Benchmark loop' not in lines, 'unexpected extra benchmark pass')
    end = lines.index('Benchmark Finished')
    done = lines.index('GravityMark 1.89 Done')
    check(lines.index('Count: 1') < end < done, 'invalid completion order')
    summary = lines[end+1:done]
    for line in (f'API: {api}', f'Platform: {platform}', 'Resolution: 1920x1080',
                 'Antialiasing: Temporal', 'Asteroids: 1,000,000'):
        check([s for s in summary if s.startswith(line.split(':')[0] + ':')] == [line],
              'unexpected benchmark configuration')

    def value(pattern):
        matches = [m[1] for line in summary if (m := re.fullmatch(pattern, line))]
        check(len(matches) == 1, 'missing or ambiguous benchmark metric')
        return matches[0]

    score = int(value(r'Score: (\d+)'))
    duration = float(value(r'Time: (\d+\.\d+) s'))
    fps = float(value(r'FPS: (\d+\.\d+)'))
    check(math.isfinite(fps) and math.isfinite(duration) and duration > 0, 'invalid benchmark metrics')
    return dict(score=score, fps=fps, benchmarkSeconds=duration)


def _timed_rows(raw):
    check(raw and len(raw) <= 16 << 20, 'missing or oversized frame-time report')
    rows = []
    for line in raw.decode('ascii').splitlines():
        m = re.fullmatch(r'\s*(\d+):\s+(\d+\.\d+)\s+(\d+\.\d+)\s+(\d+)\s*', line)
        check(m, 'invalid frame-time record')
        i, stamp, delta, pass_id = int(m[1]), float(m[2]), float(m[3]), int(m[4])
        check(math.isfinite(stamp) and math.isfinite(delta), 'invalid timer value')
        if rows:
            check(i == rows[-1][0] + 1, 'nonconsecutive frame numbers')
            check(stamp >= rows[-1][1], 'frame timestamps out of order')
            check(abs(stamp - rows[-1][1] - delta) < .000002, 'timestamp and delta disagree')
            # One invocation with -count 1 can visit several pass indices.
            # The application reports completion separately from this column.
            check(pass_id >= rows[-1][3], 'pass index moved backwards')
        else:
            check(i == 0 and delta == 0 and pass_id == 0, 'missing initial timestamp')
        rows.append((i, stamp, delta, pass_id))
    check(len(rows) >= 3 and rows[-1][1] > rows[1][1], 'missing timed interval')
    return rows


def frame_pacing(raw):
    """Summarize scene intervals after the first present, in integer microseconds."""
    rows = _timed_rows(raw)
    check(len(rows) >= 4, 'need two scenes for frame pacing')
    after = sorted(round(r[2]*1_000_000) for r in rows[3:])
    n = len(after)
    return dict(intervals=n, p95Us=after[(95*n-1)//100], p99Us=after[(99*n-1)//100],
                maxUs=after[-1], atLeast250ms=sum(t >= 250_000 for t in after),
                atLeast1s=sum(t >= 1_000_000 for t in after))


def frame_times(raw, scenes=None):
    """Read the program's -times file and optionally align it with GPU readbacks."""
    rows = _timed_rows(raw)
    if scenes is not None:
        # The app records a baseline and a start tick before the first presentation.
        check(len(rows) == len(scenes) + 2, 'frame-time and presentation counts disagree')
        # The guest and host clocks have distinct origins. Their offsets should
        # stay close across the entire pass, including fades and slow frames.
        offsets = [s['elapsedSeconds'] - r[1] for s, r in zip(scenes, rows[2:], strict=True)]
        check(all(map(math.isfinite, offsets)) and max(offsets) - min(offsets) <= 1,
              'guest frame times do not align with host presentations')
    intervals = [r[2] for r in rows[1:]]
    return dict(timestamps=len(rows), intervals=len(intervals), passIndices=sorted({r[3] for r in rows}),
                start=rows[0][1], end=rows[-1][1], deltaSum=round(math.fsum(intervals), 6),
                measuredSpan=round(rows[-1][1] - rows[1][1], 6), firstPresentSeconds=rows[2][2],
                medianSeconds=median(intervals), maxSeconds=max(intervals))


def needs_pixels(ordinal, stride):
    """Always include fade-in and the next scene, then a deterministic cadence."""
    return ordinal <= 2 or (ordinal - 1) % stride == 0


def scene_work(summary):
    """Reconcile per-presentation observations with independent launcher counters."""
    scenes = summary['scenePresentations']
    start, finish = summary['startCounters'], summary['finishCounters']
    check(scenes and summary['presented'] >= len(scenes), 'empty scene list')
    keys = ('submissions', 'draws', 'dispatches', 'indirectDraws', 'mrtDraws', 'computeBarriers', 'depthPasses')
    totals = dict.fromkeys(keys, 0)
    stride = summary.get('sampleEvery', 1)
    check(type(stride) is int and 1 <= stride <= 128, 'invalid sampling cadence')
    gpu = 'sampleEvery' in summary
    if gpu:
        check(type(summary.get('windowFrames')) is int and summary['windowFrames'] == len(scenes),
              'incomplete swapchain record')
    first = None
    hashes = set()
    loading = summary['presented'] - len(scenes)
    for ordinal, frame in enumerate(scenes, 1):
        check(frame['presented'] == loading + ordinal
              and all(type(frame[k]) is int and frame[k] >= 0 for k in (*keys, 'maxColors'))
              and 0 < frame['submissions'] and frame['indirectDraws'] <= frame['draws']
              and frame['mrtDraws'] <= frame['draws'] and frame['maxColors'] <= 8
              and (not frame['mrtDraws'] or frame['maxColors'] > 1), 'invalid scene work')
        for key in keys:
            totals[key] += frame[key]
        if gpu:
            output = frame.get('swapchain', {})
            check(type(output.get('frame')) is int and output['frame'] == ordinal
                  and output.get('mode') in ('immediate', 'mailbox', 'fifo')
                  and all(type(output.get(k)) is int and output[k] > 0 for k in ('generation', 'width', 'height'))
                  and frame.get('readback') is needs_pixels(ordinal, stride), 'invalid swapchain record')
            if not frame['readback']:
                check(not any(k in frame for k in ('variedInterior', 'interiorColors', 'interiorLitPixels',
                                                   'bgraSha256')), 'unexpected pixels without readback')
                continue
        else:
            check('swapchain' not in frame and 'readback' not in frame, 'missing swapchain mode')
        check(re.fullmatch(r'[a-f0-9]{64}', frame['bgraSha256'])
              and type(frame['interiorColors']) is int and 1 <= frame['interiorColors'] <= 4097
              and type(frame['interiorLitPixels']) is int and 0 <= frame['interiorLitPixels'] <= 1440*810
              and frame['variedInterior'] is (frame['interiorColors'] >= 64 and frame['interiorLitPixels'] >= 11664),
              'invalid scene readback')
        hashes.add(frame['bgraSha256'])
        if (first is None and frame['variedInterior'] and frame['indirectDraws'] and frame['mrtDraws']
                and frame['dispatches'] and frame['depthPasses']
                and frame['bgraSha256'] != summary['lastLoadingBgraSha256']):
            first = ordinal
    check(first and type(summary['sceneOrdinal']) is int and first == summary['sceneOrdinal'],
          'not the first qualifying scene')
    for key in ('submissions', 'draws', 'dispatches'):
        check(totals[key] == finish[key]-start[key] > 0, 'scene totals disagree with launcher for ' + key)
    return dict(**totals, loadingPresents=loading, scenePresents=len(scenes), distinctFrames=len(hashes),
                variedFrames=sum(s.get('variedInterior', False) for s in scenes), maxColors=max(s['maxColors'] for s in scenes))


def verified_metrics(data, stdout, raw_times):
    check(data.get('exitCode') == 0 and data['status'] in ('incomplete', 'benchmark-finished'),
          'the guest did not exit cleanly')
    check(data['startupVerified'] and data['inputUnchanged'] and data['creatingAsteroids']
          and data['updatingScene'] and data['deferredLight']['ready']
          and not data['pipelineFailures'], 'benchmark setup or pipeline verification failed')
    scenes = data['scenePresentations']
    check(any(s.get('variedInterior') and s['indirectDraws'] and s['dispatches'] and s['mrtDraws']
              and s['depthPasses'] and s['bgraSha256'] != data['lastLoadingBgraSha256'] for s in scenes),
          'no visible scene with GPU work')
    check(scenes[-1]['presented'] == data['presented'] and
          all(b['presented'] == a['presented'] + 1 for a, b in zip(scenes, scenes[1:])),
          'incomplete presentation record')
    result = result_from_log(stdout)
    timing = frame_times(raw_times, scenes)
    check(abs(timing['measuredSpan'] - result['benchmarkSeconds']) <= .1, 'inconsistent frame-time duration')
    check(abs(timing['intervals'] / timing['measuredSpan'] - result['fps']) <= .051,
          'inconsistent reported FPS')
    check(result['benchmarkSeconds'] <= data['elapsedSeconds'] + 0.1, 'invalid benchmark duration')
    begin = data['milestones'].get('Starting 1920x1080 Metal Benchmark')
    end = data['milestones'].get('Benchmark Finished')
    check(begin is not None and end is not None and 0 <= begin < end <= data['elapsedSeconds'],
          'missing or invalid host milestones')
    # Milestones and readbacks are rounded to milliseconds and 0.1 ms respectively.
    check(begin - .001 <= scenes[0]['elapsedSeconds'] and scenes[-1]['elapsedSeconds'] <= end + .001
          and all(a['elapsedSeconds'] <= b['elapsedSeconds'] for a, b in zip(scenes, scenes[1:])),
          'invalid host presentation order')
    check(abs(end - begin - result['benchmarkSeconds']) <= 1, 'host and guest timing disagree')
    return dict(**result, frameTimes=timing)
