"""Enter a race using Windows keyboard messages to a private Vulkan window."""
import argparse
import json
from pathlib import Path
import sys
from unittest.mock import patch

from PIL import ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arm64_apps as arm
from arm64_apps import check
from engine_games import command, worker_summary
from pointer_apps import Window, post, runner
from window import WM_KEYDOWN, WM_KEYUP

BAYSHIFT = ('31777580af1ca2f39e84de4c4407abfbdf5e784b01eca2ea4c1740ab4dd84a33',
            'be2cfc310c32ac8e5b9f692dff916b5017461925ac10a7956bdf2cea09a7b46c',
            '32be03c87ed0aab4c46ef7712fe108b53e131d944336af1eb6749aab02105a9f')
SAMPLES = (6, 33, 65, 100, 126, 160)
KEYS = {10: (13, True), 14: (13, False), 30: (ord('W'), True), 119: (ord('W'), False),
        120: (ord('D'), True), 140: (ord('D'), False), 141: (ord('W'), True), 156: (ord('W'), False)}


def exercise(opts):
    class HiddenWindow(Window):
        def __init__(self, vm, visible, *, vulkan):
            check(visible and vulkan, 'missing Vulkan presentation')
            super().__init__(vm, False, vulkan=True)

        def present_gpu(self, device, texture):
            info = super().present_gpu(device, texture)
            if info['frame'] in KEYS:
                key, down = KEYS[info['frame']]
                post(self, WM_KEYDOWN if down else WM_KEYUP, key, 1 if down else 0xc0000001)
            return info

    cmd = command(opts, actions=[
        '--swapchain', '--stop-after-present', str(SAMPLES[-1]),
        *(s for n in SAMPLES for s in ('--capture-at', str(n)))])
    with patch('window.Window', HiddenWindow):
        return runner.main(cmd[cmd.index('run'):])


def verify_race(frames):
    def count(n, rect, condition):
        return sum(condition(*rgb) for rgb in frames[n].crop(rect).getdata())

    def changed(n, rect):
        a = frames[33].crop(rect)
        b = frames[n].crop(rect)
        return sum(ImageChops.difference(a, b).convert('L').histogram()[30:])

    def pale(r, g, b):
        return r > 201 and g > 190 and b > 144

    # Initial orange menu selection, then the lap counter, clock, player car
    # and speed display. The actual driving line varies with game time.
    check(count(6, (48, 210, 275, 256), lambda r, g, b: r > 200 and g < 130 and b < 100) > 6500
          and count(6, (640, 12, 729, 72), pale) < 100, 'missing Quick Race selection')
    for n in SAMPLES[1:]:
        check(count(n, (25, 15, 131, 109), lambda r, g, b: r > 186 and g < 118) > 1300
              and count(n, (640, 12, 729, 72), pale) > 800
              and count(n, (340, 320, 468, 478), lambda r, g, b: r > 165 and r > g*1.4 and b < 110) > 2000
              and count(n, (618, 453, 780, 553), pale) > 1150, f'missing car or race HUD at {n}')
    for rect, threshold in (((643, 39, 723, 69), 400), ((631, 463, 717, 519), 525),
                            ((130, 74, 670, 306), 50000)):
        check(max(changed(n, rect) for n in SAMPLES[-3:]) > threshold, 'static timer, speed or track')


def verify(opts, report, log):
    p = arm.process(opts, report, *BAYSHIFT[1:])
    w = p['swapchain']
    check(report['status'] == 'frame-limit' and report['experimentalFamily'] == 'Mac2Graphics'
          and p['container'] == 'universal' and p['initialized'] == 959 and p['guestJitMaps'] == 0
          and p['presents'] == w['frames'] == SAMPLES[-1] and w['readbacks'] == len(SAMPLES)
          and w['keyEvents'] == len(KEYS) and not w['unhandledEvents']
          and p['draws'] > 8500 and p['gpuNanoseconds'] > 0 and p['submissions'] >= SAMPLES[-1]
          and p['mslRequests'] == p['acceptedLibraries'] >= 10
          and p['pipelineFailures'] == p['versionFallbacks'] == 0, 'incomplete IL2CPP race')
    check('Initialize engine version: 6000.7.1f1' in log and 'Forcing GfxDevice: Metal' in log
          and 'Initializing Metal device caps: '+p['device'] in log, 'unexpected Unity player')
    records = p['capturedFrames']
    check(tuple(row['present'] for row in records) == SAMPLES, 'missing race sample')
    frames = {row['present']: arm.frame(opts, row).convert('RGB') for row in records}
    check(all(f.size == (800, 600) for f in frames.values()), 'unexpected drawable dimensions')
    verify_race(frames)
    summary = {k: p[k] for k in ('presents', 'draws', 'submissions', 'renderPipelines', 'pipelineFailures',
                                  'gpuNanoseconds', 'guestThreads', 'acceptedLibraries')}
    summary.update(worker_summary(opts, p))
    summary.update(keyEvents=w['keyEvents'], readbacks=w['readbacks'], elapsedSeconds=report['elapsedSeconds'],
                   raceFPS=round((SAMPLES[-1]-SAMPLES[1])/(records[-1]['elapsedSeconds']-records[1]['elapsedSeconds']), 2))
    print(json.dumps(summary, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('app', 'engine', 'backend', 'out'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--font', type=Path, action='append', default=[])
    parser.add_argument('--timeout', type=int, default=240)
    parser.add_argument('--shared-workers', action='store_true', help='verify two native IL2CPP workers')
    parser.add_argument('--child', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    opts.test = 'il2cpp'
    opts.parallel_workers = 2 if opts.shared_workers else 1
    check(arm.bundle_digest(opts.app) == BAYSHIFT[0], 'unexpected BAYSHIFT build')
    if opts.child:
        check(not opts.verify_only, 'unexpected test mode')
        return exercise(opts)
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
    report, log = arm.run_or_load(opts, lambda _: [
        sys.executable, '-I', '-B', '-u', str(Path(__file__).resolve()), *sys.argv[1:], '--child'])
    check(arm.bundle_digest(opts.app) == BAYSHIFT[0], 'guest files changed')
    verify(opts, report, log)
    print('PASS BAYSHIFT IL2CPP race')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
