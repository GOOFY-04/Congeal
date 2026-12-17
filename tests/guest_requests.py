"""Round trip private MSL requests through Windows and pinned Xcode libraries."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
from guest_bundle import APP, check, files, macro_digest, reference_digest


def run(opts, root):
    command = [sys.executable, '-I', '-B']
    launcher = [*command, ROOT/'congeal.py', 'run', '--quiet', '--gpu', opts.gpu,
                '--digest-transfers', '--timeout', '75']
    if opts.engine:
        launcher.extend(['--engine', opts.engine.resolve()])
    if opts.backend:
        launcher.extend(['--backend', opts.backend.resolve()])
    local = dict(os.environ, RM_METALLIB_CACHE='')
    disabled = dict(local, RM_METAL_BIN='disabled')
    original = files()

    def launch(app, argument, *options, replay=None, codes=(0,)):
        report = root/'run.json'
        report.unlink(missing_ok=True)
        replay_flags = ['--metal-manifest', replay[0], '--manifest-sha256', replay[1]] if replay else []
        proc = subprocess.run([*launcher, '--report', report, *options, *replay_flags, app, '--', argument],
                              capture_output=True, timeout=90, cwd=ROOT, env=disabled if replay else local)
        check(proc.returncode in codes, f'{argument} launcher exited {proc.returncode}')
        text = report.read_text(encoding='utf-8')
        check(all(s not in text for s in ('-DBIAS=', 'kernel void', 'SCALE + BIAS', root.name)),
              'source or local directory leaked to report')
        result = json.loads(text)
        check(('metalCapture' in result) == (not replay), 'unexpected capture status')
        return result, result['processes'][-1], proc.returncode

    def compile_index(capture, result, count, reuse=False):
        meta = result['metalCapture']
        check(set(meta) == {'sources', 'requests', 'bytes', 'sha256'}
              and meta['sources'] == 1 and meta['requests'] == count, 'wrong capture metadata')
        index = capture/'requests.json'
        source, = capture.glob('*.metal')
        check(source.stat().st_size == meta['bytes'] and hashlib.sha256(index.read_bytes()).hexdigest()
              == meta['sha256'], 'capture index mismatch')
        out = root/(capture.name+'-libs')
        flags = ['--reuse', opts.manifest, '--reuse-sha256', opts.manifest_sha256] if reuse else []
        proc = subprocess.run([*command, ROOT/'tools/compile_requests.py', index, '--sha256', meta['sha256'],
                               '--out', out, *flags], cwd=ROOT, env=disabled if reuse else local,
                              capture_output=True, timeout=120)
        check(proc.returncode == 0, f'offline compilation failed for {capture.name}')
        info = json.loads(proc.stdout)
        check(info['libraries'] == count and info['reused'] == (count if reuse else 0), 'wrong library counts')
        manifest = out/'manifest.json'
        check(all((d/'.gitignore').read_text().strip() == '*' for d in (out, capture)), 'missing ignore rule')
        check('-DBIAS=' not in manifest.read_text(), 'macro values in manifest')
        return manifest, info['sha256']

    for arg, variants, calls, buffers, digest in (('TMacro', 2, 3, 3, macro_digest()),
                                                 ('TBundle', 1, 1, 2, reference_digest())):
        capture = root/arg
        report, first, _ = launch(APP, arg, '--cli', '--capture-msl', capture)
        check(len(report['processes']) == 2 and not first['manifestHits'], 'expected real child compilation')
        if arg == 'TBundle':
            check(first['implicitStdlib'] == 1, 'missing implicit standard library')
        manifest = compile_index(capture, report, variants)
        _, second, _ = launch(APP, arg, replay=manifest)
        for worker in (first, second):
            check(worker['mslRequests'] == worker['acceptedLibraries'] == calls
                  and worker['macroRequests'] == (3 if arg == 'TMacro' else 0)
                  and worker['versionFallbacks'] == worker['pipelineFailures'] == 0
                  and worker['managedSha256'] == digest and worker['hashedBuffers'] == buffers,
                  f'wrong GPU result or counters for {arg}')
        check(second['manifestHits'] == calls, 'missing exact library')
        print(f'{arg} | {variants} variants | {calls} exact hits | {buffers} readbacks verified')
    check(files() == original, 'guest bundle changed')

    # Even if an old frontend cannot handle 3.0, the original request survives.
    guest = opts.manifest.resolve().parent/'MetalGuest'
    xcode = json.loads(opts.manifest.read_bytes())
    check(hashlib.sha256(opts.manifest.read_bytes()).hexdigest() == opts.manifest_sha256.lower()
          and hashlib.sha256(guest.read_bytes()).hexdigest() == xcode['guestSha256'], 'untrusted MetalGuest')
    capture = root/'MSL3'
    report, first, code = launch(guest, '3.0', '--capture-msl', capture, codes=(0, 11))
    check(first['mslVersions'] == {'3.0': 1} and not first['versionFallbacks']
          and first['acceptedLibraries'] == int(code == 0), 'local MSL version mismatch')
    check(next(capture.glob('*.metal')).read_bytes() == (ROOT/'tests/indirect.metal').read_bytes(),
          'MSL source changed')
    if code == 11:
        failed = root/'no-libs'
        attempt = subprocess.run([*command, ROOT/'tools/compile_requests.py', capture/'requests.json',
                                  '--sha256', report['metalCapture']['sha256'], '--out', failed],
                                 cwd=ROOT, env=local, timeout=120, capture_output=True)
        check(attempt.returncode == 1 and b'failed for MSL 3.0' in attempt.stderr
              and not failed.exists() and root.name.encode() not in attempt.stderr,
              'failed compiler left partial output or an unfiltered diagnostic')
    manifest = compile_index(capture, report, 1, reuse=True)
    _, worker, _ = launch(guest, '3.0', replay=manifest)
    check(worker['mslVersions'] == {'3.0': 1} and not worker['versionFallbacks']
          and worker['manifestHits'] == worker['dispatches'] == worker['presents'] == 1
          and worker['draws'] == 2 and worker['frameSha256'] ==
          'fc2dd5f17c2c19387e8d5981b7a94eaed205aa3bbc073d39a0b4366cb7c1c6b1', 'wrong MSL 3.0 frame')
    report, worker, _ = launch(guest, '2.3', replay=manifest, codes=(125,))
    check(report['stop'] and worker['manifestMisses'] == 1 and not worker['dispatches'],
          'replay did not reject a different language version')
    print(f'MetalGuest | Windows exit {code} | exact Xcode 3.0 replay | frame verified | 2.3 rejected')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--manifest-sha256', required=True)
    parser.add_argument('--engine', type=Path)
    parser.add_argument('--backend', type=Path)
    parser.add_argument('--gpu', default='')
    with tempfile.TemporaryDirectory() as folder:
        run(parser.parse_args(), Path(folder))
