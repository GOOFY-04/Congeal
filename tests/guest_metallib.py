"""Exercise precompiled Metal libraries from an indexed native ARM64 application bundle."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tests'))
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
from guest_bundle import APP, check
from metal_manifest import load


def fingerprint(app):
    return {p.relative_to(app): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in app.rglob('*') if p.is_file()}


def run(opts):
    source = hashlib.sha256((ROOT/'tests/indirect.metal').read_bytes()).hexdigest()
    cache = load(opts.manifest, opts.manifest_sha256)
    libraries = [cache[source, version, True, None] for version in (0x20003, 0x30000)]
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        app = root/'Compute Demo.app'
        shutil.copytree(APP, app)
        main = app/'Contents/Resources'
        (main/'Empty.bundle').mkdir()
        (main/'Empty.bundle/placeholder').write_bytes(b'empty')
        (main/'default.metallib').write_bytes(libraries[0])
        # This program must not need any runtime shader compilation.
        env = dict(os.environ, RM_METAL_BIN=str(root/'no-compiler'))
        args = [sys.executable, '-I', '-B', str(ROOT/'congeal.py'), 'run', '--quiet',
                '--gpu', opts.gpu, '--digest-transfers', '--timeout', '90',
                *(['--engine', str(opts.engine.resolve())] if opts.engine else []),
                *(['--backend', str(opts.backend.resolve())] if opts.backend else [])]
        expected = hashlib.sha256()
        for version in (230, 230, 230, 300, 300, 300, 300):
            words = [version, *([0xabababab]*3), 3, 500000, 0, 0, 3, 500000, 1, 0xffffffff, 500000,
                     *([0xabababab]*3)]
            expected.update(struct.pack('<Q16I', 64, *words))
        for label, flags in (('direct', []), ('child', ['--cli'])):
            # Exercise a flat resource bundle and a macOS Contents hierarchy.
            sub = main/'Shaders.bundle'
            if flags:
                (sub/'default.metallib').unlink()
                sub = sub/'Contents/Resources'
            sub.mkdir(parents=True)
            (sub/'default.metallib').write_bytes(libraries[1])
            original = fingerprint(app)
            report = root/(label+'.json')
            imports = ['--native-imports'] if flags else []
            capacity = 2 if flags else 0
            process = subprocess.run([*args, *flags, *imports, '--compute-cache-size', str(capacity),
                                      '--report', str(report), str(app), '--', 'TFiles'],
                                     cwd=ROOT, env=env, capture_output=True, timeout=150)
            check(report.is_file(), 'no guest report')
            data = json.loads(report.read_bytes())
            stop = data.get('stop', {})
            check(process.returncode == data.get('exitCode') == 0 and data['status'] == 'guest-exited',
                  f'{label} guest returned {process.returncode} {stop.get("kind", "")} '
                  f'{stop.get("operation", "")} {stop.get("line", "")}')
            check(len(data['processes']) == 1+bool(flags) and data['guestNetwork'] is False,
                  'wrong launch mode')
            worker = data['processes'][-1]
            check((worker['nativeObjCCalls'] > 0) == bool(imports), 'wrong Objective-C import path')
            for field, value in dict(mslRequests=0, fileLibraries=5, dataLibraries=2, pipelineFailures=0,
                                     activeCommandBuffers=0, liveBlockCopies=0,
                                     debugGroups=28, debugSignposts=14, peakDebugDepth=2,
                                     computeCacheSize=capacity, computeCacheHits=5 if flags else 0,
                                     idleComputePipelines=capacity, computeCacheEvictions=0,
                                     dispatchDataBytes=0, peakDispatchDataBytes=2*len(libraries[1]),
                                     computePipelines=7, directInvocations=7, dispatches=7,
                                     hashedBuffers=7, managedUploadBytes=448, managedReadbackBytes=448,
                                     managedSha256=expected.hexdigest()).items():
                check(worker[field] == value, f'wrong {field}')
            launches = worker['dispatchDigests']
            keys = [row['functionSha256'] for row in launches]
            check(len(keys) == 7 and all(keys) and len(set(keys[:3])) == len(set(keys[3:])) == 1
                  and keys[0] != keys[3], 'wrong library identity')
            check(fingerprint(app) == original, 'changed bundle')
            check('shader pass' not in report.read_text(encoding='utf-8'), 'leaked debug group text')
            print('PASS', label, worker['device'], '5 file opens, 2 memory loads, 0 MSL requests, 448 bytes verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--manifest-sha256', required=True)
    parser.add_argument('--backend', type=Path)
    parser.add_argument('--engine', type=Path)
    parser.add_argument('--gpu', default='4060')
    try:
        run(parser.parse_args())
    except (OSError, KeyError, ValueError, subprocess.TimeoutExpired) as exc:
        print('FAIL', str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
