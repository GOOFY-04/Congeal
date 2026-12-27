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
from guest_bundle import (APP, check, concurrent_digest, files, macro_digest, reduction_digest,  # noqa: E402
                          reference_digest, threadgroup_digest)

# Allow only these exact in-tree guest fixtures to cross the network when
# --archive-host is explicit. Each pin covers source digests and all options.
ARCHIVE_REQUESTS = {
    'TMacro': 'd8db04595f9cdade0ab590ac9f1f5aff4c2c0471e8ff42026156d4f51e02bacd',
    'TReduce': '03ee20a75dee7f698d966d0ab9aa696e8b5474e425ce7d83ead89a4f29fe49b6',
    'TBundle': 'cef5dcad595ec0aa8d22213ed99fe8ea44a886a6f575ef1427c0bcb1a93d6e3e',
    'TGroups': '827561a93accc41241beae0009c850ebb708d196c10431fee6f365f8970a4e63',
    'TWConcurrent': '05afa8ad3fd51513e382b169529f98961fd26f9ea085da66d5645c3b88a8d180',
    'TJReflection': '26bfeefafb3451bdfd3f36f048f5e350004b3b2c5262aef7254abcef8a4ddcb7',
    'T4Samples': '81f9227422359b5d00e5eb909b94a3e48869fa5d9d0c6da66135690237a1a78b',
    'TURaster': '9c427958a4c954d954c1265effbc2a4af6188810be0efeef84e0731bb29a9dc1',
    'MSL3': 'd174260882ac27aeaf94eb636ea1df931f25a689385fad8751c20711cc5b78dd',
}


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

    def compile_index(capture, result, count, reuse=False, *, archive=False, reject=False):
        meta = result['metalCapture']
        check(set(meta) == {'sources', 'requests', 'bytes', 'sha256'}
              and meta['sources'] == 1 and meta['requests'] == count, 'wrong capture metadata')
        index = capture/'requests.json'
        source, = capture.glob('*.metal')
        check(source.stat().st_size == meta['bytes'] and hashlib.sha256(index.read_bytes()).hexdigest()
              == meta['sha256'], 'capture index mismatch')
        out = root/(capture.name+('-archive' if archive else '-libs'))
        flags = ['--reuse', opts.manifest, '--reuse-sha256', opts.manifest_sha256] if reuse else []
        tool = ROOT/'tools/compile_requests.py'
        if archive:
            check(opts.archive_host and not reuse and ARCHIVE_REQUESTS.get(capture.name) == meta['sha256'],
                  'unrecognized archive fixture')
            tool = ROOT/'tools/compile_archive.py'
            flags = ['--host', opts.archive_host]
        proc = subprocess.run([*command, tool, index, '--sha256', meta['sha256'],
                               '--out', out, *flags], cwd=ROOT, env=disabled if reuse else local,
                              capture_output=True, timeout=120)
        if reject:
            check(archive and proc.returncode == 1 and b'function constants' in proc.stderr
                  and not out.exists(), 'expected function constant rejection before publication')
            return None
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
        else:
            macro_report = report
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
        if opts.archive_host and arg == 'TBundle':
            compile_index(capture, report, variants, archive=True, reject=True)
            print('Function constants rejected before publishing a library')
    if opts.archive_host:
        for arg, variants, calls, buffers, digest in (
                ('TMacro', 2, 3, 3, macro_digest()), ('TReduce', 1, 1, 2, reduction_digest()),
                ('TGroups', 1, 1, 1, threadgroup_digest()), ('TWConcurrent', 1, 1, 1, concurrent_digest())):
            capture = root/arg
            if arg == 'TMacro':
                report = macro_report
            else:
                report, first, _ = launch(APP, arg, '--cli', '--capture-msl', capture)
                check(first['managedSha256'] == digest, 'unexpected initial Metal output')
            manifest = compile_index(capture, report, variants, archive=True)
            _, worker, _ = launch(APP, arg, '--native-imports', replay=manifest)
            check(worker['mslRequests'] == worker['acceptedLibraries'] == worker['manifestHits'] == calls
                  and worker['managedSha256'] == digest and worker['hashedBuffers'] == buffers
                  and not worker['versionFallbacks'] and not worker['pipelineFailures'],
                  'unexpected archive output for ' + arg)
            print(f'{arg} | system Metal archive | {calls} exact hits | {buffers} readbacks verified')
        for arg, draws, submits in [('TJReflection', 1, 1), ('T4Samples', 1, 2), ('TURaster', 14, 1)]:
            capture = root/arg
            report, first, _ = launch(APP, arg, '--cli', '--capture-msl', capture)
            manifest = compile_index(capture, report, 1, archive=True)
            _, second, _ = launch(APP, arg, '--native-imports', replay=manifest)
            check(second['manifestHits'] == 1 and first.get('frameSha256') == second.get('frameSha256'),
                  'wrong archive frame or missing request')
            for worker in (first, second):
                check(worker['draws'] == draws and worker['submissions'] == submits
                      and worker['mslRequests'] == worker['acceptedLibraries'] == 1
                      and not worker['versionFallbacks'] and not worker['pipelineFailures']
                      and not worker['dispatches'], 'wrong rendering counters for ' + arg)
                if arg == 'TJReflection':
                    # 0.5 * 255 lies exactly between two BGRA8 codes. Require
                    # a uniform result and bit equality across both compilers.
                    frames = {hashlib.sha256(bytes([191, g, 64, 102])*128).hexdigest() for g in (127, 128)}
                    check(worker['frameSha256'] in frames
                          and worker['compilationCallbacks'] == worker['presents'] == 1, 'wrong reflected draw')
            print(f'{arg} | system Metal archive | draws {draws} | checked in guest')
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
    capture_report = report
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
    if opts.archive_host:
        manifest = compile_index(capture, capture_report, 1, archive=True)
        _, worker, _ = launch(guest, '3.0', '--native-imports', replay=manifest)
        check(worker['frameSha256'] == 'fc2dd5f17c2c19387e8d5981b7a94eaed205aa3bbc073d39a0b4366cb7c1c6b1'
              and worker['manifestHits'] == worker['dispatches'] == worker['presents'] == 1
              and worker['mslVersions'] == {'3.0': 1} and worker['draws'] == 2
              and not worker['versionFallbacks'], 'wrong archived MSL 3.0 frame')
        _, worker, _ = launch(guest, '2.3', replay=manifest, codes=(125,))
        check(worker['manifestMisses'] == 1 and not worker['dispatches'], 'archive accepted the wrong dialect')
        print('MetalGuest | system Metal 3.0 archive | frame verified | 2.3 rejected')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--manifest-sha256', required=True)
    parser.add_argument('--engine', type=Path)
    parser.add_argument('--backend', type=Path)
    parser.add_argument('--gpu', default='')
    parser.add_argument('--archive-host', help='compile the pinned test shaders on this trusted Mac over SSH')
    with tempfile.TemporaryDirectory() as folder:
        run(parser.parse_args(), Path(folder))
