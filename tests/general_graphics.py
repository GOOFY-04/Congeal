"""Run a stock graphics benchmark through exactly the same launcher as compute apps.

The observer checks the SDK-independent scene and timing evidence. It never
selects a shader variant, maps a file or supplies a workload result.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from gravitymark import (BENCHMARK_ARGV, EXPECTED, OUT, TIMES, ProgressLog, SceneCapture,
                         code_pages, deferred_light_status, hashes)
from gravitymark_result import check, verified_metrics
from runner import main as launch


class Evidence:
    def __init__(self):
        self.log = ProgressLog()
        self.data = {}
        self.times = None
        self.capture = None
        self.scene = None

    def started(self, vm):
        check(not self.data, 'unexpected child process')
        pages = [code_pages(image.raw) for image in vm.image.images]
        check(pages == [130, 3140], 'unexpected image or library')
        self.data.update(verifiedArm64CodePages=pages)
        self.log.start = time.monotonic()
        # Preserve stdout itself and collect a private copy of its bytes.
        checkpoint = vm.stdout.on_write

        def observe(data, size):
            if checkpoint:
                checkpoint(data, size)
            self.log.extend(data)

        vm.stdout.on_write = observe
        vm.stdout.start = self.log.start
        vm.trace_launches = True
        self.capture = SceneCapture(vm, benchmark=True, verbose=False)
        vm.encoder.on_complete = self.capture.complete
        vm.encoder.on_present = self.present

    def present(self, frame, raw):
        cap = self.capture
        cap.present(frame, raw)
        if not cap.started:
            return
        check((frame['width'], frame['height']) == (1920, 1080)
              and frame['status'] == frame['blitStatus'] == 4, 'invalid scene frame')
        item = cap.candidates[-1]
        if (self.scene is None and item['variedInterior'] and item['indirectDraws']
                and item['dispatches'] and item['mrtDraws'] and item['depthPasses']
                and item['bgraSha256'] != cap.loading_hash):
            self.scene = bytes(raw)
            self.data['sceneOrdinal'] = len(cap.candidates)

    def finished(self, vm, code):
        enc, cap = vm.encoder, self.capture
        check(vm is cap.vm and self.log == vm.stdout, 'inconsistent observation')
        self.times = vm.extension.files.get(TIMES)
        self.data.update(
            exitCode=code, status='incomplete', elapsedSeconds=round(time.monotonic()-self.log.start, 3),
            startupVerified=bool(vm.entered_main and vm.initialized == len(vm.image.initializers)
                                 and enc.presented and enc.completed_draws and self.scene
                                 and any('Metal 1,000,000' in t for t in vm.kit.window_titles)
                                 and all(s in self.log for s in (b'Creating 1920x1080 Metal Window',
                                                               b'313 files', b'Creating SceneManager'))),
            creatingAsteroids=b'Creating 1,000,000 Asteroids' in self.log,
            updatingScene=b'Updating Scene' in self.log, milestones=self.log.times,
            deferredLight=deferred_light_status(vm.compilations),
            pipelineFailures=len(vm.pipeline_failures), presented=enc.presented,
            scenePresentations=cap.candidates, lastLoadingBgraSha256=cap.loading_hash,
        )
        # Do not retain the emulated process after the launcher closes it.
        self.capture = None


def command(opts, report):
    return ['run', '--entry', 'MacOS/GravityMark', '--no-libcxx', '--gpu', opts.gpu,
            '--msl23', '--buffer-mib', '5120', '--texture-handles', '16384', '--quiet',
            '--timeout', str(opts.timeout), '--progress', str(opts.progress),
            *(['--native-imports'] if opts.native_imports else []),
            *(['--backend', str(opts.backend.resolve())] if opts.backend else []),
            '--report', str(report), str(opts.app), '--', *BENCHMARK_ARGV[1:]]


def run(opts):
    contents = opts.app/'Contents'
    check(hashes(contents) == EXPECTED, 'unexpected application files')
    dest = opts.save.resolve()
    check(not dest.exists() and not any(p.suffix.lower() == '.app' for p in [dest, *dest.parents]),
          'choose a new output directory outside application bundles')
    dest.mkdir(parents=True)
    observer = Evidence()
    with tempfile.TemporaryDirectory() as temp:
        report = Path(temp)/'run.json'
        status = launch(command(opts, report), observer=observer)
        check(report.is_file(), 'launcher did not produce an execution report')
        execution = json.loads(report.read_bytes())
    (dest/'execution.json').write_text(json.dumps(execution, indent=2)+'\n', encoding='utf-8')
    if opts.backend:
        check(execution['backendSha256'] == hashlib.sha256(opts.backend.read_bytes()).hexdigest(),
              'unexpected Vulkan backend digest')
    check(status == 0 and execution['status'] == 'guest-exited' and execution['exitCode'] == 0
          and execution['backend'] == 'Vulkan' and execution['guestNetwork'] is False,
          'launcher did not complete normally')
    worker, = execution['processes']
    check(worker['nativeImports'] is opts.native_imports and worker['architecture'] == 'arm64'
          and worker['linkedSha256'] == [EXPECTED['MacOS/libTellusim_arm64.dylib']]
          and worker['device'] and worker['enteredMain'] and worker['draws'] and worker['dispatches']
          and worker['computePipelines'] and worker['presents'] == observer.data['presented']
          and worker['acceptedLibraries'] == worker['mslRequests'] > 0
          and worker['versionFallbacks'] == worker['mslVersions'].get('2.3', 0) > 0
          and not worker['pipelineFailures'], 'wrong guest or pipeline')
    data = observer.data
    data.update(inputUnchanged=hashes(contents) == EXPECTED)
    metrics = verified_metrics(data, observer.log.decode(errors='replace'), observer.times)
    check(observer.scene is not None, 'missing scene')
    chosen = data['scenePresentations'][data['sceneOrdinal']-1]
    check(hashlib.sha256(observer.scene).hexdigest() == chosen['bgraSha256'], 'scene digest mismatch')
    from PIL import Image
    Image.frombytes('RGBA', (1920, 1080), observer.scene, 'raw', 'BGRA').save(dest/'scene.png')
    with Image.open(dest/'scene.png') as saved:
        check(saved.tobytes('raw', 'BGRA') == observer.scene, 'saved scene changed')
    data.update(status='benchmark-finished', inputSha256=EXPECTED, **metrics)
    (dest/'summary.json').write_text(json.dumps(data, indent=2)+'\n', encoding='utf-8')
    print('PASS', worker['device'], 'Metal', metrics['score'], 'points,', metrics['fps'], 'FPS,',
          metrics['benchmarkSeconds'], 'seconds,', len(data['scenePresentations']), 'scene frames')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, default=OUT/'GravityMark Installer/GravityMark_1.89.app')
    parser.add_argument('--save', type=Path, required=True)
    parser.add_argument('--gpu', default='4060')
    parser.add_argument('--backend', type=Path, help='trusted Congeal Vulkan DLL')
    parser.add_argument('--native-imports', action='store_true')
    parser.add_argument('--timeout', type=int, default=3600)
    parser.add_argument('--progress', type=int, default=60)
    try:
        run(parser.parse_args())
    except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        print('FAIL', str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
