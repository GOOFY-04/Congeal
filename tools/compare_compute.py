"""Build a trusted ARM64 Metal test once and compare native and translated execution."""
import argparse
import ast
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tools'), str(ROOT/'tests'), str(ROOT/'pebble-lab/darwin')]
from guest_bundle import reduction_digest, threadgroup_digest  # noqa: E402
from image import Image, require  # noqa: E402
from verify_replay import verify_replays  # noqa: E402

SOURCE = ROOT/'tests/dual_compute.m'
TABLE = 256 + 256*12
SIZE = 2*8192 + 1088 + 16*TABLE
REMOTE = r"""
set -eu
umask 077
d=$(mktemp -d -t congeal)
trap 'cd / && rm -f -- "$d"/{dual_compute.m,ComputeProbe,results} && rmdir -- "$d"' EXIT
trap 'exit 1' HUP INT TERM
cd "$d"
test "$(uname -m)" = arm64
cat >dual_compute.m
xcrun clang -arch arm64 -O2 -mmacosx-version-min=13.0 -fno-objc-arc -framework Foundation -framework Metal \
    dual_compute.m -o ComputeProbe || { echo 'FAIL compiler' >&2; exit 1; }
codesign --verify --strict ComputeProbe
./ComputeProbe "$@" > results || { echo "FAIL guest-$?" >&2; exit 1; }
sysctl -n machdep.cpu.brand_string
shasum -a 256 dual_compute.m ComputeProbe results
cat ComputeProbe results
"""


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def native(host, timeout, msl3=False, *, render=False, indirect=False, strided=False,
           gbuffer=False, highlights=False):
    require(not highlights or not (render or msl3 or indirect or strided or gbuffer),
            'unexpected highlight test option')
    require(not gbuffer or not (render or msl3 or indirect or strided), 'unexpected deferred pass option')
    require(not (indirect or strided) or (render and not msl3 and not (indirect and strided)),
            'unexpected render fixture')
    require(isinstance(host, str) and re.fullmatch(
        r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,126}(@[A-Za-z0-9][A-Za-z0-9_.-]{0,252})?', host),
        'use a trusted SSH alias or user@host')
    source = (SOURCE.with_name('dual_highlights.m') if highlights else
              SOURCE.with_name('dual_gbuffer.m') if gbuffer else
              SOURCE.with_name('dual_render.m') if render else SOURCE).read_bytes()
    size = 256*16*16 if highlights else 64*8*108 if gbuffer else 64*32*4 if render else SIZE
    # Use one fixed remote file name and command for the in-tree probes.
    cmd = ['ssh', '-T', '-C', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
           '-o', 'ConnectTimeout=15', '-o', 'ClearAllForwardings=yes', '-o', 'ForwardAgent=no',
           '--', host, 'bash -c ' + shlex.quote(REMOTE) + ' congeal' + (' i' if indirect else ' s' if strided else ' 3' if msl3 else '')]
    proc = subprocess.run(cmd, input=source, capture_output=True, timeout=timeout)
    if proc.returncode:
        stage = re.search(rb'(?m)^FAIL (compiler|guest-\d+)$', proc.stderr)
        reason = stage[1].decode() if stage else 'connection or setup'
        raise ValueError(f'native {reason} failed')
    model, src, exe, output, payload = proc.stdout.split(b'\n', 4)
    require(re.fullmatch(rb'Apple M[0-9]+(?: (?:Max|Pro|Ultra))?', model), 'expected Apple Silicon')
    require(size < len(payload) <= size + (4 << 20), 'wrong native payload length')
    binary, raw = payload[:-size], payload[-size:]
    for line, name, expected in ((src, 'dual_compute.m', source), (exe, 'ComputeProbe', binary),
                                 (output, 'results', raw)):
        require(line == f'{digest(expected)}  {name}'.encode(), 'native output digest mismatch')
    image = Image(binary)
    require(image.raw == binary, 'expected a single ARM64 Mach-O')
    return model.decode(), digest(source), binary, raw


def fixture_source():
    """Read only the in-tree probe. Never forward guest captures to a host."""
    body = SOURCE.read_text(encoding='utf8').split('static const char source[] =\n', 1)[1]
    literals = body.split('";\n', 1)[0] + '"'
    return ast.literal_eval('(' + literals + ')').encode()


def archive_fixture(root, args):
    from compile_archive import build
    from metal_requests import Capture
    capture = Capture(root/'requests')
    capture.add(fixture_source(), '3.0', False, [])
    meta = capture.finish()
    return build(root/'requests/requests.json', meta['sha256'], root/'libraries', args.host, args.timeout)


def translated(binary, args):
    with tempfile.TemporaryDirectory(dir=ROOT/'target') as d:
        guest, report = Path(d)/'ComputeProbe', Path(d)/'result.json'
        guest.write_bytes(binary)
        cmd = [sys.executable, '-I', '-B', str(ROOT/'congeal.py'), 'run', '--gpu', args.gpu,
               '--backend', str(args.backend.resolve()), '--report', str(report), '--grid-runs',
               '--timeout', str(args.timeout), '--replay-records', '--replay-compute', '1', '--replay-compute', '2',
               '--replay-compute', '3', '--replay-compute', '4']
        if args.engine:
            cmd.extend(('--engine', str(args.engine.resolve())))
        if args.native_imports:
            cmd.append('--native-imports')
        env = dict(os.environ, RM_METALLIB_CACHE='')
        tail = [str(guest)]
        version = '3.0' if args.archive_3 else '2.3'
        if args.archive_3:
            archive = archive_fixture(Path(d), args)
            cmd.extend(('--metal-manifest', str(Path(d)/'libraries/manifest.json'),
                        '--manifest-sha256', archive['sha256']))
            tail.extend(('--', '3'))
            env['RM_METAL_BIN'] = 'disabled'
        p = subprocess.run([*cmd, *tail], env=env, capture_output=True, timeout=args.timeout + 20)
        require(not p.returncode and report.is_file(), 'Windows guest failed')
        info = json.loads(report.read_bytes())
    require(info['status'] == 'guest-exited' and info['exitCode'] == 0 and info['backend'] == 'Vulkan'
            and info['guestNetwork'] is False, 'unexpected launcher result')
    proc, = info['processes']
    require(proc['architecture'] == 'arm64' and proc['enteredMain'] and proc['arm64Sha256'] == digest(binary)
            and proc['device'] and proc['nativeImports'] is args.native_imports and not proc['unboundImports']
            and not proc['pipelineFailures'] and proc['mslVersions'] == {version: 1}
            and proc['manifestHits'] == int(args.archive_3) and not proc['manifestMisses']
            and proc['acceptedLibraries'] == 1 and proc['versionFallbacks'] == 0 and proc['computePipelines'] == 3,
            'unexpected guest or Metal setup')
    require(proc['submissions'] == proc['backendBatches'] == 19 and proc['dispatches'] == 20
            and proc['directInvocations'] == 133379 and not proc['indirectGridDispatches']
            and proc['outputBytes'] == len(p.stdout) == SIZE, 'incomplete guest output')
    expected = [[[1, 18, 1024, 1, 1, n, 1, 1]] for n in (32, 64)]
    expected.append([[1, 19, 2, 1, 1, 64, 1, 1], [1, 18, 131, 1, 1, 64, 1, 1]])
    expected += [[[1, 19, 8192//n, 1, 1, n, 1, 1]] for n in (32, 64) for _ in range(8)]
    require([t['gridRuns'] for t in proc['dispatchDigests']] == expected, 'unexpected grid sequence')
    verify_replays(info)
    rows = proc['computeReplays']
    require([r['submission'] for r in rows] == [1, 2, 3, 4]
            and all(r['status'] == 'identical' for r in rows[:3])
            and rows[-1]['status'] in ('identical', 'different'), 'unexpected control replay')
    require([len(r['buffers']) for r in rows] == [2, 2, 1, 1], 'replay lost an alias')
    for r, data in zip(rows, chunks(p.stdout)[:4], strict=True):
        require(r['buffers'][-1]['originalSha256'] == digest(data), 'original output differs from guest bytes')
    # The 12-byte records begin at offset 256. The entire 3328-byte buffer
    # must still be a permutation of 4-byte words when append order differs.
    if rows[-1]['status'] == 'different':
        require(4 in rows[-1]['buffers'][0]['permutationWidths'], 'changed atomic payload')
    meta = dict(gpu=proc['device'], nativeImports=proc['nativeImports'], backendSha256=info['backendSha256'],
                engineSha256=info['engineSha256'], batches=proc['backendBatches'], dispatches=proc['dispatches'],
                controlReplays=[r['status'] for r in rows])
    meta['mslVersion'] = version
    if args.archive_3:
        meta['archive'] = archive
    return meta, p.stdout


def chunks(data):
    require(len(data) == SIZE, 'unexpected result size')
    return [data[:8192], data[8192:16384], data[16384:17472],
            *(data[i:i+TABLE] for i in range(17472, SIZE, TABLE))]


def check_table(raw, width, marker=230):
    """Validate all bytes, preserving duplicates and all unused regions."""
    count = 8192//width
    require(len(raw) == TABLE and struct.unpack_from('<I', raw)[0] == count, 'wrong atomic count')
    require(raw[4:256] == b'\xcc'*252 and raw[256+count*12:] == b'\xcc'*(256-count)*12,
            'atomic write outside the counted prefix')
    records = Counter(struct.iter_unpack('<III', raw[256:256+count*12]))
    expected = Counter((i, i*17+23, width + marker*1000) for i in range(13, 8192, width))
    require(records == expected, 'wrong atomic record, value or multiplicity')
    return records


def evaluate(mac, windows, marker=230):
    a, b = chunks(mac), chunks(windows)
    for data in (a, b):
        reduced = b''.join(struct.pack('<Q', len(block))+block for block in data[:2])
        require(digest(reduced) == reduction_digest(), 'wrong reduction bytes')
        require(digest(struct.pack('<Q', 1088)+data[2]) == threadgroup_digest(), 'wrong partial group or padding')
    require(a[:3] == b[:3], 'deterministic outputs differ')
    summary = dict(bytesPerHost=SIZE, identicalControlBytes=sum(map(len, a[:3])), atomicAppend=[])
    for width, i in ((32, 3), (64, 11)):
        left, right = a[i:i+8], b[i:i+8]
        for x, y in zip(left, right, strict=True):
            require(check_table(x, width, marker) == check_table(y, width, marker), 'different winner sets')
        summary['atomicAppend'].append(dict(width=width, records=8192//width, trials=len(left),
            nativeDistinctOrders=len(set(left)), translatedDistinctOrders=len(set(right)),
            byteMatches=sum(x == y for x, y in zip(left, right, strict=True)), matchingMultisets=len(left)))
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--host', default=os.getenv('CONGEAL_MAC'), help='trusted Apple Silicon SSH host')
    p.add_argument('--backend', type=Path, default=ROOT/'target/release/reverse_molten.dll')
    p.add_argument('--engine', type=Path)
    p.add_argument('--archive-3', action='store_true', help='compare MSL 3.0 via the Mac system compiler')
    p.add_argument('--native-imports', action='store_true')
    p.add_argument('--gpu', default='4060')
    p.add_argument('--timeout', type=int, default=180)
    p.add_argument('--save', type=Path, help='new local JSON file')
    args = p.parse_args()
    require(args.host and not args.host.startswith('-') and not any(c.isspace() for c in args.host),
            'set CONGEAL_MAC to a trusted SSH host')
    require(args.gpu and 1 <= args.timeout <= 3600, 'expected a GPU filter and timeout from 1 to 3600')
    if args.save:
        require(args.save.suffix == '.json' and not args.save.exists(), 'expected a new local JSON report')
    model, sha, binary, mac = native(args.host, args.timeout, args.archive_3)
    meta, windows = translated(binary, args)
    comparison = evaluate(mac, windows, 300 if args.archive_3 else 230)
    result = dict(native=model, translated=meta, sourceSha256=sha, arm64Sha256=digest(binary),
                  comparison=comparison)
    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        with args.save.open('x', encoding='utf8') as f:
            json.dump(result, f, indent=2)
            f.write('\n')
    print(f"PASS {model} and {meta['gpu']}, {comparison['identicalControlBytes']} identical control bytes")
    for row in comparison['atomicAppend']:
        print('Atomic append', row['width'], 'lanes, distinct orders', row['nativeDistinctOrders'],
              'and', row['translatedDistinctOrders'], 'raw matches', row['byteMatches'],
              'of', row['trials'], 'matching multisets', row['matchingMultisets'])


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, KeyError, IndexError, TypeError, subprocess.TimeoutExpired) as exc:
        # Raw compiler, host and launcher messages can contain local details.
        print('FAIL', type(exc).__name__, 'in ARM64 Metal differential', file=sys.stderr)
        raise SystemExit(1)
