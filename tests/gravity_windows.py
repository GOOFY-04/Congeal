"""Recompute interleaved GravityMark 1.89 controls without a GPU.

Run with no arguments to check the public aggregate. Pass --collect with
the private directories in measurement order to reconstruct that aggregate.
Use --runtimes for the separate previous/current swapchain comparison.
On a fresh machine use the individual launchers first to verify the original
executables, libraries, binary fingerprints and scene captures.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from gravitymark_result import (  # noqa: E402
    check, frame_pacing, frame_times, needs_pixels, scene_work, verified_metrics,
)
from native_gravitymark import DEVICE, inventory, verify as native_run  # noqa: E402

PUBLIC = HERE.parent/'docs/GravityMark-Windows.json'
RUNTIMES = PUBLIC.with_name('GravityMark-Runtimes.json')
ORDER = ('native', 'gdi', 'vulkan', 'gdi', 'vulkan', 'native', 'vulkan', 'native', 'gdi')
BUILD_ORDER = ('previous', 'current', 'native', 'current', 'native', 'previous', 'native', 'previous', 'current')
CONFIG = dict(schema=1, application='GravityMark 1.89', width=1920, height=1080,
              asteroids=1000000, antialiasing='Temporal', device=DEVICE, windowed=True,
              nativeAPI='Vulkan', guestAPI='Metal', translatedBackend='Vulkan',
              sceneFiles=313, shaderRequests={'1.2': 4, '3.0': 290})
BUILD_CONFIG = dict(CONFIG, schema=2, guestPreview='Vulkan', sampleEvery=64, autoReveal=True)
IDENTITIES = ('engineSha256', 'backendSha256', 'nativeImportsSha256', 'metalManifestSha256')
BASE = ('mode', 'score', 'fps', 'benchmarkSeconds', 'firstUs', 'p95Us', 'p99Us',
        'maxUs', 'atLeast250ms', 'atLeast1s', 'intervals', 'timesSha256')
EXTRA = ('presents', 'readbacks', 'postFirstCopyWaitNs', 'timedBatches',
         'postFirstGpuNs', 'postFirstHostNs', 'firstHostNs', 'firstGpuNs', 'firstBlockVisits',
         'draws', 'dispatches', 'executionSha256')
MONITOR = ('samples', 'gpuMHz', 'gpuBusy', 'tempC', 'watts', 'cpuBusy')
OPENING = ('firstObserved100us', 'revealAt')


def sha(value):
    check(isinstance(value, str) and re.fullmatch('[a-f0-9]{64}', value), 'expected SHA-256')
    return value


def telemetry(obj, mode):
    """Select only numeric, machine-wide medians taken during the measured interval."""
    check(obj['mode'] == mode and obj['code'] == 0, 'wrong run monitor')
    active = [s for s in obj['samples'] if s['active']]
    check(active and all(s['ac'] == 1 and s['saver'] == 0 for s in active),
          'need samples on mains power without battery saver')
    check(160 <= active[-1]['s']-active[0]['s'] <= 170 and
          all(1.9 <= b['s']-a['s'] <= 3 for a, b in zip(active, active[1:])),
          'missing or unsynchronized telemetry samples')
    return dict(samples=len(active), **{k: median(s[k] for s in active) for k in MONITOR[1:]})


def collect(folders, install, app, monitors, *, runtimes=False):
    order = BUILD_ORDER if runtimes else ORDER
    exe = install/'bin/GravityMark.exe'
    check(inventory(install/'data.zip') == inventory(app/'Contents/data.zip'), 'scene assets differ')
    files = ('MacOS/GravityMark', 'MacOS/libTellusim_arm64.dylib', 'data.zip', 'browser.zip')
    input_hashes = {name: hashlib.sha256((app/'Contents'/name).read_bytes()).hexdigest() for name in files}
    identifiers, rows, displays = {}, [], set()
    if monitors is not None:
        check(len(monitors) == len(order) == len({p.resolve() for p in monitors}),
              'expected one monitor file per run')
    for i, (mode, folder) in enumerate(zip(order, folders, strict=True)):
        path = 'vulkan' if mode in ('previous', 'current') else mode
        raw = (folder/'times.txt').read_bytes()
        timing = frame_times(raw)
        check(timing['passIndices'] == list(range(6)), 'need all six segments')
        row = dict(mode=mode, firstUs=round(timing['firstPresentSeconds']*1e6),
                   timesSha256=hashlib.sha256(raw).hexdigest(), **frame_pacing(raw))
        if mode == 'native':
            result = native_run(folder, exe)
        else:
            s = json.loads((folder/'summary.json').read_bytes())
            messages = (folder/'messages.txt').read_text(encoding='ascii')
            report = (folder/'execution.json').read_bytes()
            e = json.loads(report)
            w, = e['processes']
            check(s['status'] == 'benchmark-finished' and s['timesSha256'] == row['timesSha256']
                  and s['inputSha256'] == input_hashes and e['guestMacOS'] == '13.0'
                  and e['cpuPlacement']['requested'] and e['cpuPlacement']['status'] == 'selected'
                  and e['highQoS'] == 'selected'
                  and s['executionSha256'] == hashlib.sha256(report).hexdigest()
                  and e['backend'] == 'Vulkan' and e['status'] == 'guest-exited'
                  and e['exitCode'] == 0 and e['guestNetwork'] is False and w['device'] == DEVICE
                  and w['architecture'] == 'arm64' and w['nativeImports'] and w['enteredMain']
                  and w['mslVersions'] == CONFIG['shaderRequests']
                  and w['mslRequests'] == w['acceptedLibraries'] == w['manifestHits'] == 294
                  and w['versionFallbacks'] == w['pipelineFailures'] == w['manifestMisses'] == 0,
                  'unexpected Metal execution')
            group = mode if runtimes else 'guest'
            identity = {key: sha(e[key]) for key in IDENTITIES}
            check(identifiers.setdefault(group, identity) == identity,
                  'guest engine, backend, bridge or Metal archive changed')
            result = verified_metrics(s, messages, raw)
            work = scene_work(s)
            check(all(result[key] == s[key] for key in result)
                  and s['windowFrames'] == work['scenePresents']
                  and not {'referenceSha256', 'exportPresents', 'capturedScenes'}.intersection(s)
                  and (s.get('sampleEvery') == 64 if path == 'vulkan' else 'sampleEvery' not in s)
                  and s['deferredCommands'] == s['windowFrames']-1,
                  'unexpected window settings or incomplete frames')
            if runtimes:
                start = s['milestones']['Starting 1920x1080 Metal Benchmark']
                elapsed = s['scenePresentations'][0]['elapsedSeconds'] - start
                check(s.get('windowAutoReveal') is True and start >= 0 and math.isfinite(elapsed),
                      'expected automatic preview')
                row.update(firstObserved100us=round(round(elapsed, 4)*10000), revealAt=s.get('windowRevealAt', 1))
            else:
                check('windowAutoReveal' not in s and s.get('windowRevealAt', 1) == 1, 'expected immediate preview')
            if path == 'vulkan':
                for frame in s['scenePresentations']:
                    window = frame['swapchain']
                    check(window['generation'] == 1 and window['mode'] == 'immediate',
                          'changed window or presentation mode')
                    displays.add((window['width'], window['height']))
            begin, first, end = (s[key] for key in ('startCounters', 'firstFrameCounters', 'finishCounters'))
            batches = end['gpuTimedBatches']-begin['gpuTimedBatches']
            check(batches == end['backendBatches']-begin['backendBatches'], 'missing GPU timestamps')
            readbacks = sum(bool(f.get('bgraSha256')) for f in s['scenePresentations'])
            check(readbacks == 1+s['readbackInlineFrames'] == 1+s['validationWorkerFrames'],
                  'readback and validation counts disagree')
            row.update(presents=s['windowFrames'], readbacks=readbacks,
                       firstHostNs=first['hostThreadNanoseconds']-begin['hostThreadNanoseconds'],
                       firstGpuNs=first['gpuNanoseconds']-begin['gpuNanoseconds'],
                       firstBlockVisits=first['guestBlockVisits']-begin['guestBlockVisits'],
                       postFirstCopyWaitNs=s['readbackWaitNanoseconds'], timedBatches=batches,
                       postFirstGpuNs=end['gpuNanoseconds']-first['gpuNanoseconds'],
                       postFirstHostNs=end['hostThreadNanoseconds']-first['hostThreadNanoseconds'],
                       draws=work['draws'], dispatches=work['dispatches'], executionSha256=s['executionSha256'])
        row.update((key, result[key]) for key in ('score', 'fps', 'benchmarkSeconds'))
        if monitors is not None:
            row['monitor'] = telemetry(json.loads(monitors[i].read_bytes()), path)
        rows.append(row)
    check(len(displays) == 1, 'swapchain dimensions changed')
    width, height = displays.pop()
    return dict(config=BUILD_CONFIG if runtimes else CONFIG, preview=dict(width=width, height=height, mode='immediate'),
                exeSha256=hashlib.sha256(exe.read_bytes()).hexdigest(),
                guest=identifiers if runtimes else identifiers['guest'], runs=rows)


def validate(doc):
    runtimes = doc.get('config') == BUILD_CONFIG
    order = BUILD_ORDER if runtimes else ORDER
    check(set(doc) == {'config', 'preview', 'exeSha256', 'guest', 'runs'} and (runtimes or doc['config'] == CONFIG),
          'unexpected comparison')
    display = doc['preview']
    check(set(display) == {'width', 'height', 'mode'} and display['mode'] == 'immediate'
          and all(type(display[k]) is int and display[k] > 0 for k in ('width', 'height')),
          'bad swapchain metadata')
    sha(doc['exeSha256'])
    groups = doc['guest']
    if runtimes:
        check(set(groups) == {'previous', 'current'}, 'expected two guest runtimes')
    for guest in (groups.values() if runtimes else [groups]):
        check(set(guest) == set(IDENTITIES), 'missing guest build identities')
        for value in guest.values():
            sha(value)
    if runtimes:
        check(groups['previous'] != groups['current'] and
              groups['previous']['metalManifestSha256'] == groups['current']['metalManifestSha256'],
              'need distinct runtimes using the same Metal archive')
    rows = doc['runs']
    check([r['mode'] for r in rows] == list(order), 'need three rotated blocks')
    times, executions = set(), set()
    monitor = {'monitor'} if 'monitor' in rows[0] else set()
    for row in rows:
        native = row['mode'] == 'native'
        extra = () if native else (EXTRA+OPENING if runtimes else EXTRA)
        check(set(row) == set(BASE).union(monitor, extra), 'wrong run fields')
        times.add(sha(row['timesSha256']))
        for key in set(row) - {'mode', 'timesSha256', 'executionSha256', 'monitor', 'fps', 'benchmarkSeconds'}:
            lower = 0 if key in ('atLeast250ms', 'atLeast1s') else 1
            check(type(row[key]) is int and row[key] >= lower, 'invalid integer '+key)
        # In this 1.89 workload the observed score equals the count of timed intervals,
        # including the short start tick. Always read the reported score first.
        check(0 < row['score'] == row['intervals']+2 < 1000000,
              'score inconsistent with timing evidence')
        check(0 < row['p95Us'] <= row['p99Us'] <= row['maxUs'], 'bad frame quantiles')
        check(0 <= row['atLeast1s'] <= row['atLeast250ms'] <= row['intervals']
              and bool(row['atLeast250ms']) == (row['maxUs'] >= 250000)
              and bool(row['atLeast1s']) == (row['maxUs'] >= 1000000), 'bad stall counts')
        duration, fps = row['benchmarkSeconds'], row['fps']
        check(type(duration) is float and type(fps) is float and 166 <= duration < 169 and fps > 0
              and abs((row['intervals']+2)/duration - fps) <= .051 + fps*.051/duration,
              'unexpected frame count or time')
        if not native:
            executions.add(sha(row['executionSha256']))
            n = row['presents']
            check(n == row['intervals']+1 and row['timedBatches'] >= n
                  and row['draws'] >= n and row['dispatches'] >= n, 'incomplete scene')
            check(row['postFirstCopyWaitNs'] <= row['benchmarkSeconds']*1e9
                  and row['firstHostNs'] < (row['firstUs']+100000)*1000
                  and row['firstGpuNs'] < (row['firstUs']+100000)*1000, 'impossible host or GPU timing')
            if runtimes:
                observed = row['firstObserved100us']
                expected = 5 if observed >= 40000 else 1
                check(abs(observed*100 - row['firstUs']) <= 250000 and row['revealAt'] == expected <= n,
                      'invalid automatic preview time or scene')
            stride = 1 if row['mode'] == 'gdi' else 64
            check(row['readbacks'] == sum(needs_pixels(i, stride) for i in range(1, n+1)),
                  'wrong readback count')
        if monitor:
            m = row['monitor']
            check(set(m) == set(MONITOR) and type(m['samples']) is int and 55 <= m['samples'] <= 90
                  and all(type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in m.values())
                  and min(m['gpuMHz'], m['tempC'], m['watts']) > 0
                  and max(m['cpuBusy'], m['gpuBusy']) <= 100, 'bad monitor summary')
    check(len(times) == len(rows) and len(executions) == 6, 'duplicate observations')


def summary(doc):
    validate(doc)
    rows = doc['runs']
    modes = {}
    runtimes = doc['config'] == BUILD_CONFIG
    for mode in (BUILD_ORDER if runtimes else ORDER)[:3]:
        group = [r for r in rows if r['mode'] == mode]
        item = dict(scores=[r['score'] for r in group])
        for key in ('score', 'fps', 'p95Us', 'p99Us', 'firstUs'):
            item[key] = median(r[key] for r in group)
        if mode != 'native':
            item.update(presents=sum(r['presents'] for r in group),
                        readbacks=sum(r['readbacks'] for r in group),
                        copyWaitSeconds=round(median(r['postFirstCopyWaitNs'] for r in group)/1e9, 4))
        modes[mode] = item
    if runtimes:
        previous, current, native = (modes[k] for k in BUILD_ORDER[:3])
        for mode in ('previous', 'current'):
            group = [r for r in rows if r['mode'] == mode]
            for label, key in [('hostMs', 'postFirstHostNs'), ('gpuMs', 'postFirstGpuNs')]:
                modes[mode][label] = round(median(r[key]/r['intervals']/1e6 for r in group), 3)
        return dict(modes=modes, gapPercent=round(100*(1-current['score']/native['score']), 2),
                    versusPreviousPercent=round(100*(current['score']/previous['score']-1), 2))
    native, gdi, vulkan = (modes[k] for k in ORDER[:3])
    return dict(modes=modes, gapPercent=round(100*(1-vulkan['score']/native['score']), 2),
                versusGdiPercent=round(100*(vulkan['score']/gdi['score']-1), 2),
                fewerReadbacksPercent=round(100*(1-vulkan['readbacks']/vulkan['presents']), 2))


def table(doc):
    """One printable row per observation, in execution order."""
    validate(doc)
    names = dict(native='Windows Vulkan', gdi='Metal + GDI', vulkan='Metal + Vulkan WSI',
                 previous='Previous WSI', current='Current WSI')
    for i, row in enumerate(doc['runs']):
        values = [str(i+1), names[row['mode']], f"{row['score']:,}", f"{row['fps']:.1f}",
                  f"{row['firstUs']/1e6:.3f}", f"{row['p95Us']/1000:.2f}", f"{row['p99Us']/1000:.2f}"]
        if 'presents' in row:
            values.append(f"{row['readbacks']:,}/{row['presents']:,}")
        else:
            values.append('—')
        if 'monitor' in row:
            m = row['monitor']
            values.extend([f"{m['gpuBusy']:g}%", f"{m['tempC']:g}"])
        yield '| ' + ' | '.join(values) + ' |'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--collect', type=Path, nargs=9, metavar='RUN')
    parser.add_argument('--monitors', type=Path, nargs=9, metavar='JSON')
    parser.add_argument('--install', type=Path)
    parser.add_argument('--app', type=Path)
    parser.add_argument('--save', type=Path)
    parser.add_argument('--runtimes', action='store_true', help='compare two swapchain runtimes with native Vulkan')
    parser.add_argument('--table', action='store_true', help='print Markdown rows instead of JSON')
    args = parser.parse_args()
    if args.collect:
        if not args.app or not args.install:
            parser.error('supply --install and --app for private runs')
        doc = collect(args.collect, args.install, args.app, args.monitors, runtimes=args.runtimes)
    else:
        if any((args.app, args.install, args.monitors, args.save)):
            parser.error('these flags require --collect')
        doc = json.loads((RUNTIMES if args.runtimes else PUBLIC).read_bytes())
    check(doc['config'] == (BUILD_CONFIG if args.runtimes else CONFIG), 'different experiment requested')
    result = summary(doc)
    if args.save:
        with args.save.open('x', encoding='utf-8', newline='\n') as f:
            f.write(json.dumps(doc, indent=2, allow_nan=False)+'\n')
    if args.table:
        print(*table(doc), sep='\n')
    else:
        print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
