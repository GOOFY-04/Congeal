"""Compare split Metal render libraries in one ARM64 binary on two hosts."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'tools'))
from compare_compute import digest, native  # noqa: E402
from compile_archive import build  # noqa: E402
from image import require  # noqa: E402
from metal_archive import inspect_archive  # noqa: E402
from metal_manifest import load  # noqa: E402
from metal_requests import read_requests  # noqa: E402

# Only forward the two fixed shader literals and the exact descriptor in dual_render.m.
PIN = 'cc5d820becd3d5b64ebba1e58b8ab2021b3bf9df70fefdb8c3511420a63047a6'


def reference(msl3, indirect=False, strided=False):
    # Blue and red independently check the fragment and vertex dialects.
    # The instance ID determines green. Fragment position determines alpha.
    flag = 255 if msl3 else 0
    pixels = bytearray()
    for y in range(32):
        for x in range(64):
            index = 32*y + x % 32
            skip = index % 7 == 2 if x < 32 else index % 11 == 3
            if (indirect and skip) or (strided and y % 8 >= 6):
                pixels.extend((0, 255, 255, 255))  # yellow BGRA clear
            else:
                pixels.extend((flag, 255*(x >= 32), flag, 255*(y < 16)))
    return bytes(pixels)


def validate_pair(index, meta):
    require(meta == dict(requests=2, sources=2, bytes=593, sha256=PIN), 'unrecognized render capture')
    requests, links = read_requests(index, PIN, include_links=True)
    require([key[1:] for key in requests] == [(0x30000, False, None)]*2 and links == [
        dict(vertex=1, fragment=0, vertexSha256=digest(b'tile'), fragmentSha256=digest(b'shade'),
             colors=[80], depth=0, stencil=0, samples=1)], 'wrong request order or render pair')
    return requests


def verify_libraries(index, pin, requests):
    libs = load(index, pin)
    require(list(libs) == list(requests), 'library order differs from request order')
    tables = [inspect_archive(data, '3.0', False)[1] for data in libs.values()]
    require(tables == [{'shade': 1}, {'tile': 0}], 'unexpected extra stages in a render library')


def launch(directory, args, original, archive=None):
    guest = directory/'RenderProbe'
    report = directory/('replay.json' if archive else 'capture.json')
    command = [sys.executable, '-I', '-B', str(ROOT/'congeal.py'), 'run', '--gpu', args.gpu,
               '--backend', str(args.backend.resolve()), '--report', str(report), '--timeout', str(args.timeout)]
    if args.strided:
        command.extend(['--guest-macos', '14.0'])
    if args.engine:
        command.extend(['--engine', str(args.engine.resolve())])
    if args.native_imports:
        command.append('--native-imports')
    env = dict(os.environ, RM_METALLIB_CACHE='')
    if archive:
        env['RM_METAL_BIN'] = 'disabled'
        command.extend(['--metal-manifest', str(directory/'libraries/manifest.json'),
                        '--manifest-sha256', archive['sha256']])
    else:
        command.extend(['--msl23', '--capture-msl', str(directory/'requests')])
    tail = [str(guest)]
    if args.indirect or args.strided:
        tail.extend(('--', 'i' if args.indirect else 's'))
    run = subprocess.run([*command, *tail], capture_output=True, timeout=args.timeout+20, env=env)
    require(run.returncode == 0 and guest.read_bytes() == original, 'guest exit or executable changed')
    info = json.loads(report.read_bytes())
    require(info['status'] == 'guest-exited' and info['exitCode'] == 0 and info['backend'] == 'Vulkan'
            and info['guestMacOS'] == ('14.0' if args.strided else '13.0')
            and info['guestNetwork'] is False and ('metalCapture' in info) == (archive is None)
            and info['backendSha256'] == digest(args.backend.read_bytes()), 'unexpected host result')
    if args.engine:
        require(info['engineSha256'] == digest((args.engine/'unicorn.dll').read_bytes()), 'changed CPU engine')
    proc, = info['processes']
    require(proc['architecture'] == 'arm64' and proc['enteredMain'] and proc['arm64Sha256'] == digest(original)
            and proc['device'] and proc['nativeImports'] is args.native_imports and not proc['unboundImports']
            and proc['outputBytes'] == len(run.stdout) == 8192 and not proc['pipelineFailures']
            and proc['mslRequests'] == proc['acceptedLibraries'] == proc['distinctSources'] == 2
            and not proc['manifestMisses'] and not proc['diskCacheHits']
            and proc['draws'] == (2048 if args.indirect else 4 if args.strided else 1)
            and proc['submissions'] == proc['backendBatches'] == 1,
            'unexpected guest output or render setup')
    require(proc['mslVersions'] == {('3.0' if archive else '2.3'): 2}
            and proc['manifestHits'] == (2 if archive else 0) and proc['versionFallbacks'] == (0 if archive else 2)
            and info.get('metalManifestSha256') == (archive['sha256'] if archive else None),
            'wrong shader language or compiler')
    batches = proc['batchedIndirectDraws']
    require(type(batches) is int and (0 < batches <= 2046 if args.indirect and args.native_imports else batches == 0),
            'unexpected batched indirect draws')
    require(run.stdout == reference(bool(archive), args.indirect, args.strided), 'incorrect BGRA pixels')
    return info, run.stdout


def run(args):
    model, source_hash, binary, apple = native(args.host, args.timeout, render=True, indirect=args.indirect,
                                              strided=args.strided)
    require(apple == reference(True, args.indirect, args.strided), 'unexpected native pixels')
    with tempfile.TemporaryDirectory(dir=ROOT/'target') as tmp:
        root = Path(tmp)
        (root/'RenderProbe').write_bytes(binary)
        first, capped = launch(root, args, binary)
        index = root/'requests/requests.json'
        requests = validate_pair(index, first['metalCapture'])
        archive = build(index, PIN, root/'libraries', args.host, args.timeout)
        verify_libraries(root/'libraries/manifest.json', archive['sha256'], requests)
        second, translated = launch(root, args, binary, archive)
    require(apple == translated and capped != translated, 'unexpected differential')
    proc = second['processes'][0]
    require(first['processes'][0]['device'] == proc['device']
            and all(first.get(k) == second.get(k) for k in ('engineSha256', 'backendSha256', 'nativeImportsSha256')),
            'different runtime or GPU')
    return dict(native=model, gpu=proc['device'], sourceSha256=source_hash, arm64Sha256=digest(binary),
                engineSha256=second['engineSha256'], backendSha256=second['backendSha256'],
                nativeImports=proc['nativeImports'], nativeImportsSha256=second.get('nativeImportsSha256'),
                draws=proc['draws'], dynamicStride=args.strided, batchedIndirectDraws=proc['batchedIndirectDraws'],
                libraries=archive['libraries'], captureSha256=PIN,
                archiveSha256=archive['sha256'], pixels=len(apple)//4, bgraSha256=digest(apple),
                cappedBgraSha256=digest(capped), manifestHits=proc['manifestHits'],
                versionFallbacks=proc['versionFallbacks'])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host', default=os.getenv('CONGEAL_MAC'), help='trusted Apple Silicon SSH host')
    p.add_argument('--gpu', default='4060')
    p.add_argument('--engine', type=Path)
    p.add_argument('--backend', type=Path, default=ROOT/'target/release/reverse_molten.dll')
    p.add_argument('--native-imports', action='store_true')
    mode = p.add_mutually_exclusive_group()
    mode.add_argument('--indirect', action='store_true', help='encode 1024 draws of each indirect form')
    mode.add_argument('--strided', action='store_true', help='verify four dynamic vertex stride setters')
    p.add_argument('--timeout', type=int, default=180)
    p.add_argument('--save', type=Path)
    args = p.parse_args()
    require(args.gpu and 1 <= args.timeout <= 3600, 'expected a GPU filter and a bounded timeout')
    if args.save:
        require(args.save.suffix == '.json' and not args.save.exists(), 'expected a new local report')
    result = run(args)
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        with args.save.open('x', encoding='utf8') as f:
            json.dump(result, f, indent=2)
            f.write('\n')
    print('PASS', result['native'], 'and', result['gpu'], result['draws'], 'draws,',
          result['batchedIndirectDraws'], 'batched,', result['pixels'],
          'identical pixels, two isolated MSL 3.0 libraries and a verified MSL 2.3 control')


if __name__ == '__main__':
    try:
        main()
    except (KeyError, ValueError, TypeError, OSError, IndexError, subprocess.SubprocessError) as exc:
        print('FAIL', type(exc).__name__, 'in ARM64 render differential', file=sys.stderr)
        raise SystemExit(1)
