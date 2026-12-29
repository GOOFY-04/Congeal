"""Replay input on a private Vulkan window using a pinned ARM64 game."""
import argparse
import json
from pathlib import Path
import sys
from unittest.mock import patch

from PIL import ImageChops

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


def exercise(opts):
    class HiddenWindow(Window):
        def __init__(self, vm, visible, *, vulkan):
            check(visible and vulkan, 'missing Vulkan presentation')
            super().__init__(vm, False, vulkan=True)

        def present_gpu(self, device, texture):
            info = super().present_gpu(device, texture)
            check(not self.preview_visible() and (info['width'], info['height']) == (960, 540), 'unexpected host window')
            n = info['frame']
            if n in STEPS:
                x, y, msg = STEPS[n]
                pointer(self, x, y, msg)
            return info

    cmd = command(opts)
    start = cmd.index('--stop-after-present')
    cmd[start:cmd.index(str(opts.app))] = ['--swapchain', '--stop-after-present', str(SAMPLES[-1]),
                                          *(s for n in SAMPLES for s in ('--capture-at', str(n)))]
    with patch('window.Window', HiddenWindow):
        return runner.main(cmd[cmd.index('run'):])


def verify(opts, report):
    p = arm.process(opts, report, *DIRECTORS[1:])
    check(report['experimentalFamily'] == 'Apple7' and p['initialized'] == 12706
          and p['guestThreads'] > 1 and report['status'] == 'frame-limit', 'UE did not reach the frame limit')
    w = p['swapchain']
    check(w['frames'] == p['presents'] == SAMPLES[-1] and w['readbacks'] == len(SAMPLES)
          and w['pointerEvents'] == len(STEPS) and (w['width'], w['height']) == (960, 540),
          'unexpected Vulkan presentations or input')
    check(not p['pipelineFailures'] and p['draws'] > 10000 and p['dispatches'] > 1000
          and p['gpuTimedBatches'] > 0 and p['gpuNanoseconds'] > 0
          and p['parallelRenderChildren'] > 0 and p['depthAttachmentCopies'] > 0,
          'missing GPU work or failed pipeline')
    records = p['capturedFrames']
    check(tuple(row['present'] for row in records) == SAMPLES, 'missing scene sample')
    frames = {row['present']: arm.frame(opts, row) for row in records}
    check(all(f.size == (960, 540) for f in frames.values()), 'unexpected game resolution')
    verify_title(frames[3])
    verify_menu(frames[24])
    verify_interaction(frames)
    summary = {k:p[k] for k in ('presents', 'draws', 'dispatches', 'submissions', 'renderPipelines',
                                'computePipelines', 'pipelineFailures', 'gpuNanoseconds', 'guestThreads')}
    summary.update(pointerEvents=w['pointerEvents'], readbacks=w['readbacks'],
                   elapsedSeconds=report['elapsedSeconds'], menuSeconds=records[1]['elapsedSeconds'])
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
