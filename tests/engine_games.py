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


def command(opts, *, actions=None):
    family = '2002' if opts.test == 'il2cpp' else '7'
    cmd = arm.options(opts) + ['--guest-cpus', str(max(2, opts.parallel_workers)), '--experimental-family', family,
                               '--capture-frames', str(opts.out/'frames')]
    if opts.test == 'il2cpp':
        for path in opts.font:
            cmd += ['--font', str(path)]
        if actions is None:
            actions = ['--stop-after-present', '72', '--key-tap', '6-9:space', '--key-tap', '27-30:space',
                       '--capture-at', '3', '--capture-at', '20', '--capture-at', '46', '--capture-at', '72']
        return [*cmd, '--preload-dylib', 'Frameworks/GameAssembly.dylib', '--map-mib', '6144',
                *actions, str(opts.app), '--', '-force-metal', '-screen-width', '960', '-screen-height', '540',
                '-screen-fullscreen', '0', '-logFile', '-']
    return [*cmd, '--reserve-gib', '128', '--metal-heap-mib', '3072',
            '--stop-after-present', '3', '--capture-at', '3',
            str(opts.app), '--', '-windowed', '-ResX=960', '-ResY=540', '-NoSplash', '-NoSound',
            '-unattended', '-stdout']


def worker_summary(opts, p):
    if not opts.shared_workers:
        check('parallel' not in p, 'expected the cooperative guest scheduler')
        return {}
    stats = p['parallel']
    check(stats['workers'] == opts.parallel_workers and
          stats['nativeRounds'] == stats['sharedRounds'] >= stats['mappedRounds'] > 0 and
          stats['mappedSlices'] >= 2*stats['mappedRounds'] and stats['peakSharedMappings'] > 0 and
          stats['maxConcurrentEngines'] >= 2 and stats['overlapSeconds'] > 0 and
          stats['sharedFallbacks'] == stats['replayedSlices'] == 0,
          'expected concurrent native execution with idle host buffer mappings')
    return {k: stats[k] for k in ('nativeRounds', 'mappedRounds', 'mappedSlices', 'peakSharedMappings',
                                  'maxConcurrentEngines', 'overlapSeconds', 'sharedFallbacks', 'replayedSlices')}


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
    return dict(**worker_summary(opts, p), stage='data-chooser', keyEvents=p['keyEventsSent'], pipelinesFailed=p['pipelineFailures'],
                **{k:p[k] for k in ('initialized', 'presents', 'draws', 'submissions', 'mslRequests')})


def verify_title(frame):
    """Check the title, subtitle and bar separately. Reject a clear or placeholder."""
    def count(region, predicate):
        return sum(predicate(*color[:3]) for color in frame.crop(region).getdata())
    paper = count((54, 207, 337, 241), lambda r, g, b: min(r, g, b) > 175 and max(r, g, b)-min(r, g, b) < 24)
    amber = lambda r, g, b: r > 185 and 95 < g < 190 and b < 90
    word = count((56, 240, 164, 277), amber)
    progress = count((58, 305, 332, 313), amber)
    background = count((400, 100, 800, 400), lambda r, g, b: 15 < r < 50 and r <= g <= b < 65)
    check(800 < paper < 2700 and 225 < word < 1000 and 10 < progress < 670 and background > 110000,
          'unexpected UE loading screen')


def verify_ue(opts, report):
    p = arm.process(opts, report, *DIRECTORS[1:])
    check(report['experimentalFamily'] == 'Apple7' and p['initialized'] == 12706
          and p['sparseReservedBytes'] >= 77 << 30 and p['guestThreads'] > 1,
          'failed before game thread')
    stage = 'game-thread'
    if p['deviceRequests'] and p.get('metalHeapCreates', 0) and p['peakMetalHeapBytes']:
        stage = 'metal-heaps'
    if p['submissions'] and p['gpuTimedBatches'] and p['gpuNanoseconds'] > 0:
        stage = 'gpu-submissions'
    if stage == 'gpu-submissions' and p['dataLibraries']:
        stage = 'gpu-libraries'
    if p.get('renderPipelines') and stage == 'gpu-libraries':
        stage = 'gpu-pipelines'
    if p['draws'] and stage in ('gpu-submissions', 'gpu-libraries', 'gpu-pipelines'):
        stage = 'gpu-draws'
    if p['presents'] >= 3 and p['draws'] and p['gpuNanoseconds'] and not p['pipelineFailures']:
        check(report['status'] == 'frame-limit', 'unexpected guest stop')
        record, = p['capturedFrames']
        check(record['present'] == 3, 'unexpected UE capture')
        frame = arm.frame(opts, record)
        check(frame.size == (960, 540), 'unexpected UE dimensions')
        verify_title(frame)
        check(p.get('parallelRenderPasses', 0) > 0 and p.get('parallelRenderChildren', 0) > 0
              and p.get('depthAttachmentCopies', 0) > 0 and p['dispatches'] > 0,
              'missing graphics work during UE loading')
        stage = 'first-frames'
    workers = worker_summary(opts, p) if stage == 'first-frames' else {}
    if workers:
        s = p['parallel']
        check(s['sparseRounds'] == s['sharedRounds'] and s['mappedHeapRounds'] > 0 and
              s['peakHeapMappings'] > 0, 'missing UE heap mappings')
        workers.update((k, s[k]) for k in ('sparseTouches', 'mappedHeapRounds', 'peakHeapMappings'))
    return dict(**workers, stage=stage, status=report['status'], unwrittenDrawables=p.get('unwrittenDrawables', 0),
                renderPipelines=p.get('renderPipelines', 0), **{k:p.get(k, 0) for k in (
        'initialized', 'presents', 'draws', 'submissions', 'mslRequests', 'sparseReservedBytes',
        'sparseCommittedBytes', 'guestThreads', 'gpuNanoseconds', 'gpuTimedBatches',
        'metalHeapCreates', 'sharedMetalHeapCreates', 'peakMetalHeapBytes', 'pipelineFailures',
        'dataLibraries', 'computePipelines', 'dispatches', 'parallelRenderPasses', 'parallelRenderChildren',
        'maxOpenRenderChildren', 'depthAttachmentCopies')})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('test', choices=('il2cpp', 'ue5'))
    for name in ('app', 'engine', 'backend', 'out'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--timeout', type=int, default=600)
    parser.add_argument('--font', type=Path, action='append', default=[])
    parser.add_argument('--shared-workers', action='store_true', help='verify two native shared workers')
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    opts.parallel_workers = 2 if opts.shared_workers else 1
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
    if opts.test == 'ue5' and summary['stage'] != 'first-frames':
        print('INCOMPLETE UE5 reached %s. No validated rendered scene.' % summary['stage'])
        return 2
    print('PASS', summary['stage'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
