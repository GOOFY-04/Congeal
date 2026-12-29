"""Run pinned, user-supplied ARM64 game builds. No data files are distributed."""
import argparse
from pathlib import Path
import json
import subprocess
import sys

from PIL import ImageChops

sys.path.insert(0, str(Path(__file__).resolve().parent))
import arm64_apps as arm
from arm64_apps import check

# Hash the expanded files and the selected image, not the ZIP metadata.
PAL = ('1673f732b1244df68f0f99baddc1397a05f78b518ae54ab9961421045eca8278',
       '79d9d1ca087bff097749224087328ec28d7359eb05a4a3015fa3d6ae77b75465',
       '542541c56289b8e325661bbfe7d0f5746e32ab8473befcdc28633409e006607b')
DIRECTORS = ('3b4f606646c710ea5d33b0f5f1813f2cd478985d76bdf680dbc589036d59f4f2',
             '98c1fef1e128f1802143cf47d8083d86a02157fd2f6d917111d805d2b3ea5bcc',
             '025947741d8245748833485fe9b387617a8f5683213c68c4267c4b52febd65e1')


def command(opts):
    family = '2002' if opts.test == 'il2cpp' else '7'
    cmd = arm.options(opts) + ['--guest-cpus', '2', '--experimental-family', family,
                               '--capture-frames', str(opts.out/'frames')]
    if opts.test == 'il2cpp':
        for path in opts.font:
            cmd += ['--font', str(path)]
        return [*cmd, '--preload-dylib', 'Frameworks/GameAssembly.dylib', '--map-mib', '6144',
                '--stop-after-present', '72', '--key-tap', '6-9:space', '--key-tap', '27-30:space',
                '--capture-at', '3', '--capture-at', '20', '--capture-at', '46', '--capture-at', '72',
                str(opts.app), '--', '-force-metal', '-screen-width', '960', '-screen-height', '540',
                '-screen-fullscreen', '0', '-logFile', '-']
    return [*cmd, '--reserve-gib', '128', '--metal-heap-mib', '3072',
            '--stop-after-present', '3', '--capture-at', '3',
            str(opts.app), '--', '-windowed', '-ResX=960', '-ResY=540', '-NoSplash', '-NoSound',
            '-unattended', '-stdout']


def verify_il2cpp(opts, report, log):
    p = arm.process(opts, report, *PAL[1:])
    check(report['status'] == 'frame-limit' and 'exitCode' not in report and 'exitCode' not in p
          and report['experimentalFamily'] == 'Mac2Graphics'
          and p['container'] == 'universal' and p['guestJitMaps'] == 0
          and p['keyEventsSent'] == 4 and p['keyEventsPending'] == 0
          and p['presentLimit'] == p['presents'] == 72 and p['draws'] > 216
          and p['submissions'] >= 72 and p['mslRequests'] == p['acceptedLibraries'] >= 6
          and p['pipelineFailures'] == p['versionFallbacks'] == 0 and p['gpuNanoseconds'] > 0
          and p['largestReservation'] >= 4 << 30, 'incomplete IL2CPP run')
    check('Initialize engine version: 6000.7.0f1' in log and 'Forcing GfxDevice: Metal' in log
          and 'Initializing Metal device caps: '+p['device'] in log, 'unexpected Unity player')
    frames = {row['present']: arm.frame(opts, row).convert('RGB') for row in p['capturedFrames']}
    check(list(frames) == [3, 20, 46, 72] and all(im.size == (800, 600) for im in frames.values()),
          'unexpected captures')
    # The first key advances the two distinct notices. The second opens
    # the in-game data folder chooser. Timing of the loading text varies.
    for n in (3, 20):
        im = frames[n]
        check(sum(sum(rgb)>420 for rgb in im.getdata()) > 3500, 'missing notice text')
    delta = ImageChops.difference(frames[3], frames[20]).convert('L')
    check(sum(delta.histogram()[25:]) > 8500, 'unchanged first notice')
    last = frames[72]

    def folders(box):
        return sum(r>180 and g>105 and b<110 for r,g,b in last.crop(box).getdata())

    check(folders((228, 129, 268, 218)) > 400 and folders((112, 160, 220, 221)) > 120,
          'missing data folder or sidebar icons')
    check(sum(sum(rgb)>400 for rgb in last.crop((120, 50, 680, 122)).getdata()) > 200,
          'missing folder chooser heading')
    return dict(stage='data-chooser', keyEvents=p['keyEventsSent'], pipelinesFailed=p['pipelineFailures'],
                **{k:p[k] for k in ('initialized', 'presents', 'draws', 'submissions', 'mslRequests')})


def verify_ue(opts, report):
    p, = report['processes']
    check(p['architecture'] == 'arm64' and p['arm64Sha256'] == DIRECTORS[1]
          and report['backend'] == 'Vulkan' and not report['guestNetwork']
          and report['backendSha256'] == arm.digest(opts.backend)
          and report['engineSha256'] == arm.digest(opts.engine/'unicorn.dll')
          and p['enteredMain'] and p['initialized'] == p['initializers']+p['libraryInitializers'] == 12706
          and p['sparseReservedBytes'] >= 77 << 30 and p['guestThreads'] > 1,
          'failed before game thread')
    stage = 'game-thread'
    if p['presents'] >= 3 and p['draws'] and p['gpuNanoseconds'] and not p['pipelineFailures']:
        arm.process(opts, report, *DIRECTORS[1:])
        check(report['status'] == 'frame-limit', 'unexpected guest stop')
        frame = arm.frame(opts, p['capturedFrames'][0])
        check(frame.convert('L').getextrema()[1] - frame.convert('L').getextrema()[0] > 16,
              'empty UE drawable')
        stage = 'first-frames'
    return dict(stage=stage, status=report['status'], **{k:p[k] for k in (
        'initialized', 'presents', 'draws', 'submissions', 'mslRequests', 'sparseReservedBytes',
        'sparseCommittedBytes', 'guestThreads')})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('test', choices=('il2cpp', 'ue5'))
    for name in ('app', 'engine', 'backend', 'out'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--timeout', type=int, default=600)
    parser.add_argument('--font', type=Path, action='append', default=[])
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    check(arm.bundle_digest(opts.app) == (PAL if opts.test == 'il2cpp' else DIRECTORS)[0],
          'unexpected bundle contents')
    if opts.test == 'il2cpp':
        data = opts.app/'Contents/Resources/Data/il2cpp_data/Metadata/global-metadata.dat'
        with data.open('rb') as stream:
            check(stream.read(4) == bytes.fromhex('af1bb1fa'), 'missing IL2CPP metadata')
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
        with (opts.out/'launcher.log').open('xb') as log:
            rc = subprocess.run(command(opts), stdout=log, stderr=subprocess.STDOUT,
                                timeout=opts.timeout+120).returncode
        check(not rc or opts.test == 'ue5', 'unexpected launcher failure')
    report = json.loads((opts.out/'report.json').read_text(encoding='utf8'))
    log = (opts.out/'launcher.log').read_text(encoding='utf8', errors='replace')
    if opts.test == 'il2cpp':
        summary = verify_il2cpp(opts, report, log)
    else:
        summary = verify_ue(opts, report)
    print(json.dumps(summary, sort_keys=True))
    if summary['stage'] == 'game-thread':
        print('INCOMPLETE UE5 reached the game thread. No validated rendered scene.')
        return 2
    print('PASS', summary['stage'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
