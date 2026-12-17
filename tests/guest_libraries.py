"""Run a Mach-O dependency tree with Metal calls in its shared leaf."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from guest_bundle import check, linear_digest

APP = ROOT/'target/guest-libraries/Library Demo.app'


def hashes():
    return {p.relative_to(APP): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in APP.rglob('*') if p.is_file()}


def run(gpu, native):
    before = hashes()
    check(len(before) == 6, 'run tools/build-guest-libraries.sh first')
    cmd = [sys.executable, '-I', '-B', str(ROOT/'congeal.py')]
    inspected = subprocess.run([*cmd, 'inspect', str(APP)], cwd=ROOT, capture_output=True, timeout=20)
    check(inspected.returncode == 0, 'inspection failed')
    header = json.loads(inspected.stdout)
    check(header['candidates'] == ['MacOS/Library Demo'], 'unexpected main image')
    with tempfile.TemporaryDirectory() as td:
        report = Path(td)/'run.json'
        args = ['run', '--quiet', '--digest-readbacks', '--gpu', gpu, '--report', str(report),
                *(['--native-imports'] if native else []), str(APP)]
        result = subprocess.run([*cmd, *args], cwd=ROOT, capture_output=True, timeout=90)
        check(result.returncode == 0 and not result.stdout and report.is_file(), 'guest failed')
        raw = report.read_bytes()
    data = json.loads(raw)
    check(data['backend'] == 'Vulkan' and not data['guestNetwork']
          and data['status'] == 'guest-exited' and data['exitCode'] == 0, 'guest did not complete')
    worker, = data['processes']
    for record in header, worker:
        check(record['architecture'] == 'arm64' and record['initializers'] == 1
              and record['linkedLibraries'] == 4 and record['transitiveLibraries'] == 2
              and record['libraryInitializers'] == 4 and record['metalImports'] == ['MTLCreateSystemDefaultDevice'],
              'dependency graph mismatch')
    libs = Path('Contents/Frameworks')
    names = ['Plugin/left.dylib', 'Plugin/right.dylib', 'Plugin/helper.dylib', 'base.dylib']
    check(worker['linkedSha256'] == [before[libs/name] for name in names]
          and all(name.encode() not in raw for name in names), 'incorrect library digests or exposed paths')
    check(worker['enteredMain'] and worker['initialized'] == 5 and worker['nativeImports'] is native
          and not worker['unboundImports'] and worker['exitCode'] == 0, 'guest initialization failed')
    # The shared TX fixture synchronizes the linear view first and then its
    # whole backing buffer. Only the latter includes the surrounding padding.
    check(worker['device'] and worker['dispatches'] == 1 and worker['submissions'] == worker['backendBatches'] == 3
          and worker['acceptedLibraries'] == worker['mslRequests'] == worker['computePipelines'] == 1
          and not worker['pipelineFailures'] and not worker['versionFallbacks']
          and worker['linearTextures'] == 2 and worker['linearSynchronizations'] == 1
          and worker['synchronizedTextures'] == worker['synchronizedBuffers'] == worker['hashedBuffers'] == 1
          and worker['managedTextureReadbackBytes'] == 256 and worker['managedReadbackBytes'] == 5120,
          'unexpected TX submissions or synchronization, rebuild the guest libraries')
    check(worker['managedSha256'] == linear_digest(), 'GPU output differs from independent CPU calculation')
    check(before == hashes(), 'guest files changed')
    print('PASS', worker['device'], '4 guest libraries, 5 constructors, 64 texels and row padding verified')


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--gpu', default='')
    p.add_argument('--native-imports', action='store_true')
    opts = p.parse_args()
    try:
        run(opts.gpu, opts.native_imports)
    except (KeyError, ValueError, OSError, TypeError, subprocess.TimeoutExpired) as exc:
        print('FAIL', str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
