"""Replay input on a hidden or visible Vulkan window using a pinned ARM64 game."""
import argparse
import json
from pathlib import Path
import sys
import time
from unittest.mock import patch

from PIL import Image, ImageChops, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arm64_apps as arm
from arm64_apps import check
from engine_games import DIRECTORS, command, verify_title
from pointer_apps import Window, pointer, runner, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_MOUSEMOVE


def verify_menu(frame):
    def count(region, condition):
        return sum(condition(*pixel[:3]) for pixel in frame.crop(region).getdata())
    title = count((58, 150, 332, 181), lambda r, g, b: min(r, g, b) > 195)
    button = count((60, 261, 208, 283), lambda r, g, b: r > 205 and 110 < g < 194 and b < 85)
    board = count((660, 197, 900, 305), lambda r, g, b: max(r, g, b) < 45)
    house = count((478, 175, 620, 294), lambda r, g, b: r > 140 and g < 137 and b < 100)
    grass = count((606, 26, 778, 156), lambda r, g, b: 65 < g < 177 and g > b+14)
    road = count((493, 317, 719, 463), lambda r, g, b: r > g > b and r > 147)
    check(1000 < title < 2400 and 2700 < button < 3256 and board > 20000, 'UE menu is missing')
    check(1000 < house < 3500 and grass > 14500 and road > 23000, 'UE 3D backdrop is missing')


def checkpoint(vm, present):
    # Every window callback runs on the submitter with guest CPUs parked.
    # Read only cumulative counts. No timing probes in the dispatch loop.
    p = vm.extension.threads.parallel
    return dict(present=present, elapsedNs=time.perf_counter_ns(), hostCpuNs=time.thread_time_ns(),
                workerCpuNs=sum(p.shared.pool.worker_times()) if p.shared.pool else 0,
                blocks=vm.extension.threads.block_visits, longOverlapNs=p.busy_ns,
                fullLongOverlapNs=p.large_width_ns[p.workers],
                sharedBlocks=p.shared.blocks, waitNs=vm.encoder.wait_ns,
                serviceWindowNs=p.window_ns, serviceWindowLongNs=p.window_long_ns,
                serviceWindowFullNs=p.window_full_ns, serviceWindowBlocks=p.window_blocks,
                serviceWindows=p.window_rounds, serviceWindowLongSlices=p.window_long)


def scene_delta(points, count, p):
    check([r['present'] for r in points] == [1, 24, count], 'missing UE time boundary')
    start, menu, end = points
    s = p['parallel']
    totals = dict(longOverlapNs=sum(s['largeEngineWidthNanoseconds'][1:]),
                  fullLongOverlapNs=s['largeEngineWidthNanoseconds'][-1],
                  sharedBlocks=s['sharedBlocks'], waitNs=p['waitNanoseconds'])
    check(all(0 <= start[k] <= menu[k] <= end[k] <= v for k, v in totals.items()),
          'non-monotonic UE timing or block sample')
    delta = {k: end[k] - menu[k] for k in totals}
    check(delta['fullLongOverlapNs'] <= delta['longOverlapNs'], 'invalid full-width overlap')
    return delta


def gameplay(points, count):
    # Count actual CPU consumed by the emulator threads, separate from wall
    # intervals with two engines in flight. The caller also runs lane zero.
    check([r['present'] for r in points] == list(range(24, count+1)), 'missing in-game frame sample')
    intervals = [{k: b[k] - v for k, v in a.items()} for a, b in zip(points, points[1:])]
    check(all(min(row.values()) >= 0 and row['elapsedNs'] > 0
              and row['fullLongOverlapNs'] <= row['longOverlapNs'] <= row['elapsedNs']
              and row['sharedBlocks'] <= row['blocks'] for row in intervals), 'invalid gameplay interval')
    total = {k: points[-1][k] - v for k, v in points[0].items() if k != 'present'}
    check(total['blocks'] > 0, 'no gameplay blocks')
    return dict(**total, frames=len(intervals),
                averageCpuCores=round((total['workerCpuNs'] + total['hostCpuNs']) / total['elapsedNs'], 4),
                sharedBlockPercent=round(100 * total['sharedBlocks'] / total['blocks'], 2),
                longOverlapPercent=round(100 * total['longOverlapNs'] / total['elapsedNs'], 3),
                serviceWindowPercent=round(100 * total.get('serviceWindowLongNs', 0) / total['elapsedNs'], 3),
                framesWithWorkerOverlap=sum(row['longOverlapNs'] + row.get('serviceWindowLongNs', 0) > 0
                                            for row in intervals),
                framesWithLongOverlap=sum(row['longOverlapNs'] > 0 for row in intervals),
                framesWithFullOverlap=sum(row['fullLongOverlapNs'] > 0 for row in intervals))


def exercise(opts):
    steps, samples = dict(STEPS), SAMPLES
    if opts.crew:
        samples += CREW
        steps.update(crew_steps())

    class ReplayWindow(Window):
        def __init__(self, vm, visible, *, vulkan):
            check(visible and vulkan, 'missing Vulkan presentation')
            super().__init__(vm, opts.window, vulkan=True)

        def _input(self, hwnd, msg, wp, lp):
            # Keep real desktop input out of the replay. Window management
            # (including WM_CLOSE) still goes through the normal dispatcher.
            return not opts.window and super()._input(hwnd, msg, wp, lp)

        def present_gpu(self, device, texture):
            info = super().present_gpu(device, texture)
            check(self.preview_visible() == opts.window and (info['width'], info['height']) == (960, 540),
                  'unexpected host window')
            if opts.window:
                stats = self.vm.extension.drawable_preview.stats
                stats['visibleFrames'] = stats.get('visibleFrames', 0) + 1
            n = info['frame']
            if opts.shared_workers and (n == 1 or n >= 24):
                stats = self.vm.extension.drawable_preview.stats
                point = checkpoint(self.vm, n)
                if n in (1, 24, samples[-1]):
                    stats.setdefault('ueCheckpoints', []).append(point)
                if n >= 24:
                    stats.setdefault('ueGameplay', []).append(point)
            if opts.crew and n == 50:
                # Read a completed capture from the preceding frame. The
                # candidates and prices vary between runs of the shipping app.
                if finish := getattr(self.vm.extension, 'finish_capture', None):
                    finish()
                with Image.open(opts.out/'frames/frame-000049.png') as frame:
                    click(steps, 51, *hire_button(frame))
            if n in steps:
                x, y, msg = steps[n]
                if opts.window:
                    # Use drawable coordinates at the Win32-to-AppKit boundary.
                    # Never send clicks to a visible HWND or capture the mouse.
                    op = {WM_MOUSEMOVE: 'mouseMoved:', WM_LBUTTONDOWN: 'mouseDown:', WM_LBUTTONUP: 'mouseUp:'}
                    self.events.append((op[msg], x, y))
                else:
                    pointer(self, x, y, msg)
            return info

    cmd = command(opts)
    start = cmd.index('--stop-after-present')
    cmd[start:cmd.index(str(opts.app))] = ['--swapchain', '--stop-after-present', str(samples[-1]),
                                          *(s for n in samples for s in ('--capture-at', str(n)))]
    with patch('window.Window', ReplayWindow):
        return runner.main(cmd[cmd.index('run'):])


def verify(opts, report):
    p = arm.process(opts, report, *DIRECTORS[1:])
    check(report['experimentalFamily'] == 'Apple7' and p['initialized'] == 12706
          and p['guestThreads'] > 1 and report['status'] == 'frame-limit', 'UE did not reach the frame limit')
    w = p['swapchain']
    samples = SAMPLES + (CREW if opts.crew else ())
    events = len(STEPS) + (len(crew_steps()) + 3 if opts.crew else 0)
    check(w['frames'] == p['presents'] == samples[-1] and w['readbacks'] == len(samples)
          and w.get('visibleFrames', 0) == (samples[-1] if opts.window else 0)
          and w['pointerEvents'] == events and (w['width'], w['height']) == (960, 540),
          'unexpected Vulkan presentations or input')
    check(not p['pipelineFailures'] and p['draws'] > 10000 and p['dispatches'] > 1000
          and p['gpuTimedBatches'] > 0 and p['gpuNanoseconds'] > 0
          and p['parallelRenderChildren'] > 0 and p['depthAttachmentCopies'] > 0,
          'missing GPU work or failed pipeline')
    records = p['capturedFrames']
    check(tuple(row['present'] for row in records) == samples, 'missing scene sample')
    frames = {row['present']: arm.frame(opts, row) for row in records}
    check(all(f.size == (960, 540) for f in frames.values()), 'unexpected game resolution')
    verify_title(frames[3])
    verify_menu(frames[24])
    verify_interaction(frames)
    summary = {k:p[k] for k in ('presents', 'draws', 'dispatches', 'submissions', 'renderPipelines',
                                'computePipelines', 'pipelineFailures', 'gpuNanoseconds', 'guestThreads')}
    summary.update(pointerEvents=w['pointerEvents'], readbacks=w['readbacks'], visibleFrames=w.get('visibleFrames', 0),
                   elapsedSeconds=report['elapsedSeconds'], menuSeconds=records[1]['elapsedSeconds'],
                   menuToFinalSeconds=round(records[-1]['elapsedSeconds'] - records[1]['elapsedSeconds'], 6))
    if opts.crew:
        verify_crew(frames)
        summary['crew'] = 1
    if opts.shared_workers:
        s = p['parallel']
        check(s['nativeRounds'] == s['sharedRounds'] == s['sparseRounds'] >= s['mappedHeapRounds'] > 0
              and s['peakHeapMappings'] >= 100 and s['workers'] == opts.parallel_workers
              and 2*s['sharedRounds'] <= s['sharedSlices'] <= opts.parallel_workers*s['sharedRounds']
              and 2 <= s['maxConcurrentEngines'] <= opts.parallel_workers and s['overlapSeconds'] > 0
              and s['replayedSlices'] == 0 and s['sharedFallbacks'] == 0,
              'UE shared ARM64 work did not run with idle heap views')
        summary['parallel'] = {k: s[k] for k in (
            'nativeRounds', 'sharedSlices', 'sparseTouches', 'mappedHeapRounds', 'peakHeapMappings',
            'reusedBufferTables', 'sharedFallbacks', 'replayedSlices', 'maxConcurrentEngines',
            'overlapSeconds', 'wallSeconds')}
        if p.get('parallelCaller'):
            check(0 <= s['serviceWindowLongSlices'] <= s['serviceWindowSlices']
                  and s['serviceWindows'] <= s['serviceWindowSlices'] <= (s['workers'] - 1) * s['serviceWindows']
                  and 0 <= s['serviceWindowFullOverlapNs'] <= s['serviceWindowLongOverlapNs']
                  <= s['serviceWindowOverlapNs'], 'inconsistent ARM64 service window counters')
            summary['parallel'].update((k, v) for k, v in s.items() if k.startswith('serviceWindow'))
        for key in ('largeOverlapSeconds', 'largeOverlapRounds', 'committedPoolImports', 'sharedBlocks',
                    'skippedSpinSlices', 'skippedShortStarts', 'selectedPastHead', 'nativeTraps',
                    'updatedBufferTables', 'committedHeapQueries', 'committedBulkCalls', 'committedEmptyNotifies',
                    'committedQueuedNotifies',
                    'shortServiceTurns', 'committedBlockDisposals', 'skippedPartialSpins', 'committedResourceSends',
                    'deferredViewSyncs', 'committedReaderJoins', 'committedTextureLinks', 'engineWidthNanoseconds',
                    'largeEngineWidthNanoseconds', 'repeatedWaitBackoffs', 'preferredLongPeers',
                    'joinedServiceTurns', 'joinedWaitTurns', 'workerTextRegions',
                    'wakeProbeTurns', 'wakeProbePeers', 'wakeProbeStops',
                    'sameEngineSlices', 'reassignedSlices', 'committedStorageQueries', 'repeatedUnlockBackoffs',
                    'privateWorkerCPUNanoseconds', 'sharedCloseNanoseconds', 'parallelRefreshViews',
                    'refreshOverlapNanoseconds', 'computeStops', 'computeSlices', 'computeLongSlices',
                    'computeBlocks', 'spinComputeStops', 'spinComputeSlices', 'spinComputeLongSlices',
                    'spinComputeBlocks', 'pairedProbeStops', 'pairedProbeSlices', 'pairedProbeLongSlices',
                    'pairedProbeBlocks', 'commandDescriptorSends', 'committedTextureQueries',
                    'committedHeapPlacements', 'committedRenderSends', 'committedPassSends', 'committedEmptyPools'):
            if key in s:  # Also accept archived reports from older engines.
                summary['parallel'][key] = s[key]
        for key in ('guestBlockVisits', 'hostThreadNanoseconds', 'waitNanoseconds', 'reusedPlacementRequirements',
                    'unchangedAttachmentTextures', 'batchedPassSends', 'deferredVertexDefaults', 'interleavedResourceQueries',
                    'batchedEmptyPoolCloses', 'batchedRenderPoolSends', 'batchedDirectDraws', 'batchedFloatStates',
                    'metalBuilds', 'submissionWorkers'):
            if key in p:
                summary[key] = p[key]
        if 'ueCheckpoints' in w:
            summary['afterMenu'] = scene_delta(w['ueCheckpoints'], samples[-1], p)
        if 'ueGameplay' in w:
            summary['gameplay'] = gameplay(w['ueGameplay'], samples[-1])
        render_messages = sum(p.get(k, 0) for k in ('batchedRenderBindings', 'batchedRenderStates',
                                                    'batchedIndexedDraws', 'batchedIndirectDraws'))
        check(0 <= s.get('committedEmptyPools', 0) <= s.get('committedPoolImports', 0)
              and 0 <= s.get('committedRenderSends', 0) <= render_messages
              and 0 <= s.get('committedPassSends', 0) <= p.get('batchedPassSends', 0)
              and 0 <= s.get('committedTextureQueries', 0) <= p.get('batchedTextureQueries', 0),
              'inconsistent worker Objective-C counts')
        if 'spinComputeStops' in s:
            check(0 <= s['spinComputeLongSlices'] <= s['spinComputeSlices'] <= s['spinComputeStops'] <= s['computeStops']
                  and s['spinComputeSlices'] <= s['computeSlices']
                  and 0 <= s['spinComputeBlocks'] <= s['computeBlocks'],
                  'inconsistent compute work after spin exits')
        if 'submissionWorkers' in p:
            a = p['submissionWorkers']
            # The guard converts endpoints and whole durations separately.
            # Allow at most one nanosecond of rounding per wait.
            check(0 <= a['rounds'] <= a['attempts']
                  and 0 <= a.get('skippedCost', 0) <= 8*a.get('costBackoffs', 0) <= 8*a['attempts']
                  and 0 <= a.get('refreshBackoffs', 0) <= a.get('refreshedHandoffs', 0) <= a['attempts']
                  and 0 <= a.get('refreshNanoseconds', 0) <= a['handoffNanoseconds']
                  and a['rounds'] <= a['slices'] <= (opts.parallel_workers - 1) * a['rounds']
                  and 0 <= a['largeOverlapNanoseconds'] <= a['overlapNanoseconds'] <= a['waitNanoseconds'] + a['rounds'],
                  'inconsistent guarded submission overlap')
        if 'metalBuilds' in p:
            b = p['metalBuilds']
            check(0 <= b['resumedAfterPeerWork'] <= b['completed'] <= b['submitted'],
                  'inconsistent pipeline completions')
    else:
        check('parallel' not in p, 'expected the cooperative guest scheduler')
    print(json.dumps(summary, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('app', 'engine', 'backend', 'out'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--timeout', type=int, default=900)
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--window', action='store_true', help='show the Vulkan window during scripted input')
    parser.add_argument('--crew', action='store_true', help='hire an affordable recruit and inspect the crew panel')
    parser.add_argument('--shared-workers', action='store_true', help='use native shared CPU workers')
    parser.add_argument('--worker-count', type=int, choices=(2, 4), help='shared worker limit (default 2)')
    opts = parser.parse_args()
    check(not opts.worker_count or opts.shared_workers, 'worker count requires --shared-workers')
    opts.parallel_workers = (opts.worker_count or 2) if opts.shared_workers else 1
    opts.test = 'ue5'
    check(arm.bundle_digest(opts.app) == DIRECTORS[0], 'unexpected UE build')
    if opts.child:
        check(not opts.verify_only, 'unexpected test mode')
        return exercise(opts)
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
    report, _ = arm.run_or_load(opts, lambda _: [
        sys.executable, '-I', '-B', '-u', str(Path(__file__).resolve()), *sys.argv[1:], '--child'])
    check(arm.bundle_digest(opts.app) == DIRECTORS[0], 'guest files changed')
    verify(opts, report)
    print('PASS UE5 window input')
    return 0


STEPS = {
    26: (116, 271, WM_MOUSEMOVE), 28: (116, 271, WM_LBUTTONDOWN), 30: (116, 271, WM_LBUTTONUP),
    37: (559, 515, WM_MOUSEMOVE), 39: (559, 515, WM_LBUTTONDOWN), 41: (559, 515, WM_LBUTTONUP),
}
# The first releases of the test sampled the panel at frame 45. The
# opening animation can still be in flight then. Keep two fully settled
# samples and the same visual assertions on both, including all prices.
SAMPLES = (3, 24, 30, 35, 37, 42, 47, 49)


CREW = (53, 57, 60, 64, 68, 72, 76, 80, 85, 88, 92, 96)


def click(steps, first, x, y):
    for delta, message in enumerate((WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP)):
        steps[first+2*delta] = (x, y, message)


def crew_steps():
    steps = {}
    click(steps, 62, 930, 61)  # Close Recruits
    click(steps, 73, 532, 515)  # Crew
    click(steps, 85, 458, 155)  # Inspect the first member
    return steps


def hire_button(frame):
    for y in (179, 291):
        for x in (585, 759):
            pixels = frame.crop((x-24, y-14, x+24, y+14)).convert('RGB').getdata()
            if 415 < sum(r > 208 and 115 < g < 198 and b < 96 for r, g, b in pixels) < 850:
                return x, y
    raise ValueError('no affordable recruit in this run')


def verify_crew(frames):
    def count(n, rect, predicate):
        return sum(predicate(*c[:3]) for c in frames[n].crop(rect).getdata())

    def changed(n, rect):
        old, new = (frames[i].crop(rect).convert('RGB') for i in (49, n))
        return sum(ImageChops.difference(old, new).convert('L').histogram()[20:])

    hire_button(frames[49])
    # Verify a changed balance and daily upkeep, the removal of the
    # fourth card and a new character strip. No exact name or cost is fixed.
    check(any(changed(n, (901, 102, 940, 113)) > 10
              and changed(n, (895, 121, 940, 132)) > 35
              and count(n, (738, 281, 780, 300), lambda r, g, b: max(r, g, b) < 56) > 720
              and changed(n, (10, 474, 188, 528)) > 4200 for n in (60, 64)),
          'recruitment did not update the roster and finances')
    for n in (92, 96):
        check(changed(n, (702, 16, 744, 28)) > 9 and changed(n, (840, 15, 858, 27)) > 12
              and count(n, (13, 474, 179, 525), lambda r, g, b: g > 130 and g > 1.45*r and b > 57) > 30,
              'cash or crew HUD did not persist')
        # The rank changes the color of the portrait ring. Check its
        # outline and textured interior independently of the hue.
        face = frames[n].crop((845, 95, 871, 121)).convert('RGB')
        # Crew view with a loaded portrait, stats, Gear and Dismiss.
        check(count(n, (365, 165, 756, 463), lambda r, g, b: max(r, g, b) < 48) > 100000
              and count(n, (833, 83, 887, 134), lambda r, g, b: max(r, g, b) > 150) > 200
              and sum(ImageStat.Stat(face).stddev) > 30
              and count(n, (777, 189, 897, 202), lambda r, g, b: min(r, g, b) > 150) > 36
              and count(n, (776, 457, 856, 478), lambda r, g, b: min(r, g, b) > 130) > 25
              and count(n, (862, 459, 938, 479), lambda r, g, b: r > 90 and r > 1.5*g and b < 145) > 80,
              'crew details or management actions missing')


def verify_interaction(frames):
    def changed(first, last, rect):
        a, b = (frames[n].crop(rect).convert('RGB') for n in (first, last))
        return sum(ImageChops.difference(a, b).convert('L').histogram()[9:])

    def count(frame, region, condition):
        return sum(condition(*c[:3]) for c in frames[frame].crop(region).getdata())

    check(changed(24, 30, (57, 256, 211, 288)) > 2250, 'New run never highlighted')
    # The starting vehicle and lighting vary between launches. Check its
    # silhouette, both HUD strips, the clock and the cleared leaderboard.
    for n in (35, 37):
        check(count(n, (359, 501, 602, 527), lambda r, g, b: max(r, g, b) < 66) > 4200
              and count(n, (618, 15, 755, 29), lambda r, g, b: min(r, g, b) > 153) > 80
              and count(n, (428, 309, 501, 338), lambda r, g, b: max(r, g, b) < 74) > 500
              and changed(24, n, (660, 197, 900, 305)) > 17000, 'missing live game scene')
    check(changed(35, 42, (619, 13, 655, 30)) >= 8, 'game clock did not advance')
    for n in SAMPLES[-2:]:
        check(count(n, (440, 327, 938, 478), lambda r, g, b: max(r, g, b) < 50) > 69000,
              'no recruitment panel')
        for y in (179, 291):
            for x in (585, 759):
                amber = count(n, (x-24, y-14, x+24, y+14),
                              lambda r, g, b: r > 208 and 115 < g < 198 and b < 96)
                # A randomized recruit can cost more than the initial cash.
                # In that case the price is red and the button is disabled.
                red = count(n, (x-143, y-6, x-64, y+10),
                            lambda r, g, b: r > 150 and g < 94 and b < 129 and r > 2*g)
                dim = count(n, (x-24, y-14, x+24, y+14),
                            lambda r, g, b: 97 < r < 144 and 67 < g < 112 and b < 55 and r > g+22)
                check((415 < amber < 850 and dim < 90 and red < 8)
                      or (amber < 40 and 475 < dim < 810 and 30 < red < 155),
                      'missing recruitment action or inconsistent price')
    check(changed(37, 49, (440, 79, 806, 314)) > 47000, 'second click had no visible effect')


if __name__ == '__main__':
    raise SystemExit(main())
