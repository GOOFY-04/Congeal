"""Integration test of the public launcher with a separately obtained Mac app.

Only this test knows about Geekbench. Results contain no raw console text,
input paths, arguments, license data, hardware serials or submission URLs.
"""
import argparse
import hashlib
import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
INPUTS = {
    '6.7.1': {
        'geekbench6': 'f82d24a42623019d4c1b349636278409b271e4384ffbb1293d6072dd90a1895c',
        'geekbench_aarch64': 'eadf81b27b00db097785f798b25019a0529d86b4521217f3141d59970be1e9be',
        'geekbench-workload.plar': '9c31be18bc5fd6aad6e8992c1c84562596d49f291140816626719027b563e614',
        'geekbench.plar': '37147119620bd912d4140478f46faf9ed89b63281866d7c977765949c1edc2b3',
    },
    '7.1.0': {
        'geekbench7': '9b94cac80170812d8d1f2429c1c4879a209eba5e7ef1c207ef3b16f89610204b',
        'geekbench_aarch64': '3a6ce8c66aaa6047f05147baf5963a947c5938518faaa1bf09fca0a05d1118f6',
        'geekbench-workload.plxr': '0f7f578005775cb934272c0bf4837f730e680d66891d56764d0ebb2f1adb2bcf',
        'geekbench.plxr': 'a390a930275370c3c9db690e43f159593b0a204e01714102cab2aa4189f36bd1',
    },
    '7.1.2': {
        'geekbench7': 'e0d5327f274e347efb238dd287b20f1fd4ec1421fb79f79ae43d47d8244fa369',
        'geekbench_aarch64': 'a49fedbe51c3ed977366bd1c871f1f74863dbb99b88fa3f3c6e4b7da73f45f86',
        'geekbench-workload.plxr': '0f7f578005775cb934272c0bf4837f730e680d66891d56764d0ebb2f1adb2bcf',
        'geekbench.plxr': 'e96081b6c1530d63ce2e8b5ced0a4d98dd4f96b9e74d7ca670b930dec2d5e613',
    },
}
PARENT = {
    '6.7.1': 'b6cdffb58f336a5339ebddfee62ea32416fa181fd4b21690519ef456130a07d4',
    '7.1.0': 'e260038905e113ae825af32bf47330cc3ce461cdfecc38721826dc2b81e491b9',
    '7.1.2': '073bea0a94f2558fe2269c90fbe6e6c482e3b4cb7eb12f7e0fbbe664d5307c6c',
}
V7_WORKLOADS = ['Background Blur', 'Face Tracking', 'Super Resolution', 'Horizon Detection',
                'Photo Filter', 'Video Filter', 'RAW', 'Feature Matching', 'Path Tracer',
                'Particle Physics', 'Fluid Simulation']
WORKLOADS = {
    '6.7.1': ['Background Blur', 'Face Detection', 'Horizon Detection', 'Edge Detection',
              'Gaussian Blur', 'Feature Matching', 'Stereo Matching', 'Particle Physics'],
    '7.1.0': V7_WORKLOADS,
    '7.1.2': V7_WORKLOADS,
}


def check(condition, why):
    if not condition:
        raise ValueError(why)


def verify_inputs(root, version):
    check(version in INPUTS, 'unsupported test fixture version')
    for name, expected in INPUTS[version].items():
        with (root/'Resources'/name).open('rb') as file:
            actual = hashlib.file_digest(file, 'sha256').hexdigest()
        check(actual == expected, 'fixture digest mismatch for ' + name)


def summarize(version, report, console, benchmark):
    """Preserve a stopped execution even if it never reaches Metal enumeration."""
    try:
        return _summarize(version, report, console, benchmark)
    except (KeyError, ValueError):
        if report.get('status') != 'blocked' or not report.get('stop'):
            raise
        return dict(version=version, cleanExit=False, mode='benchmark' if benchmark else 'list',
                    exitCode=None, exitPropagated=False, score=None, outcome='incomplete')


def _summarize(version, report, console, benchmark):
    check(report['backend'] == 'Vulkan' and report['guestNetwork'] is False,
          'expected isolated Vulkan guest')
    check(len(report['processes']) == 2, 'launcher did not start exactly one worker')
    parent, worker = report['processes']
    check(worker['parent'] == parent['pid'] and parent['parent'] is None,
          'unexpected guest process tree')
    check(parent['arm64Sha256'] == PARENT[version] and
          worker['arm64Sha256'] == INPUTS[version]['geekbench_aarch64'], 'unexpected ARM64 images')
    check(parent['enteredMain'] and worker['enteredMain'] and
          parent['forkRequests'] == parent['execRequests'] == parent['waits'] == 1,
          'guest launcher did not use fork, exec and wait')
    check(worker['deviceEnumerations'] > 0 and worker['device'] and
          worker['device'].encode() in console and b'Metal' in console, 'Metal device was not reported')
    check(not parent['outputBytes'] and worker['outputBytes'] == len(console),
          'stdout does not match the worker checkpoints')
    exited = report.get('status') == 'guest-exited'
    exit_code = report.get('exitCode')
    consistent = (exited and type(exit_code) is int and 0 <= exit_code <= 255
                  and parent.get('exitCode') == worker.get('exitCode') == exit_code
                  and parent.get('childExitCodes') == [exit_code])
    clean = consistent and exit_code == 0
    details = dict(version=version, cleanExit=clean, mode='benchmark' if benchmark else 'list',
                   device=worker['device'], gpuDispatches=worker['dispatches'], score=None,
                   exitCode=exit_code, exitPropagated=consistent)
    if not benchmark:
        check(clean and not worker['dispatches'] and not worker['computePipelines'],
              'device enumeration must exit cleanly without workloads')
        details.update(outcome='device-listed')
        return details

    checkpoints = {item['bytes']: item for item in worker.get('checkpoints', [])}
    lines, stages, pos = console.splitlines(keepends=True), [], 0
    result_stage = False
    boundaries = []
    unexpected = 0
    for raw in lines:
        pos += len(raw)
        line = raw.strip().decode('utf-8', errors='replace')
        if line.startswith('Running '):
            name = line[len('Running '):].strip()
            if name not in WORKLOADS[version] or pos not in checkpoints:
                unexpected += 1
                continue
            stages.append(dict(workload=name, begin=checkpoints[pos]['dispatches']))
            boundaries.append(pos)
        if len(stages) == len(WORKLOADS[version]) and re.match(
                r'^(Uploading (?:results|the results)|Benchmark (?:complete|finished))\b', line, re.I):
            if not result_stage and pos in checkpoints:
                boundaries.append(pos)
            result_stage = True
        # Never treat a subtest, iteration count or estimated throughput as a score.
        score = re.fullmatch(r'Metal Score\s*:?\s+([1-9]\d{0,8})', line)
        if score and clean and len(stages) == len(WORKLOADS[version]):
            details['score'] = int(score.group(1))
    for i, item in enumerate(stages):
        stop = stages[i+1]['begin'] if i+1 < len(stages) else worker['dispatches']
        item['dispatches'] = stop - item['begin']
        del item['begin']
    full = (not unexpected and [s['workload'] for s in stages] == WORKLOADS[version]
            and all(s['dispatches'] > 0 for s in stages)
            and (result_stage or details['score'] is not None)
            and worker['computePipelines'] > 0 and worker['submissions'] > 0
            and not worker['pipelineFailures'] and not worker['versionFallbacks']
            and worker['acceptedLibraries'] == worker['mslRequests'] > 0)
    if not full:
        details['score'] = None
    if full and len(boundaries) == len(stages)+1:
        details['stageOffsets'] = boundaries
    offline = bool(worker.get('deniedNetworkCalls')) and result_stage
    details.update(stages=stages, unverifiedStages=unexpected, reachedResults=result_stage,
                   offlineRequest=offline, outcome=(
        'score-reported' if details['score'] is not None else
        'workloads-complete-offline' if full and offline and consistent else
        'workloads-complete-no-score' if full else 'incomplete'))
    return details


def capture(args, version, timeout, progress):
    # Keep raw output private even on a guest failure. The same bytes are
    # compared against the launcher's byte offsets when the worker exits.
    start = time.monotonic()
    console = bytearray()
    names = {b'Running ' + name.encode() for name in WORKLOADS[version]}

    def listen(pipe, guest):
        for line in pipe:
            if guest:
                console.extend(line)
                if progress and line.strip() in names:
                    print(f'{time.monotonic()-start:.1f}s | {line.strip().decode()}', file=sys.stderr, flush=True)
            elif progress:
                engine = re.fullmatch(rb'Congeal \| engine SHA256 ([a-f0-9]{64})', line.strip())
                if engine:
                    print('Engine SHA256', engine[1][:12].decode(), file=sys.stderr, flush=True)
                    continue
                match = re.match(rb'Congeal \| pid (\d+) \| ([\d.]+)s \| (\d+) threads \| (\d+) events \| '
                                 rb'(\d+) dispatches \| \d+ draws \| ([\d.]+)s backend', line)
                if match:
                    pid, seconds, threads, events, dispatches, backend = (s.decode() for s in match.groups())
                    suffix = re.fullmatch(
                        rb' \| ([\d.]+)s sleep \| (\d+) MiB mapped \| (\d+) MiB buffers \| '
                        rb'(guest service|image \d+\+0x[0-9a-f]+) \| (\d+) direct threads \| (\d+) linear textures'
                        rb' \| (\d+) guest block visits( \| [\d.]+s GPU \(\d+/\d+\))?',
                        line[match.end():].rstrip())
                    more = ''
                    if suffix:
                        sleep, _, buffers, location, direct, textures, visits, gpu = (
                            (s or b'').decode() for s in suffix.groups())
                        more = (f' | {sleep}s sleep | {buffers} MiB buffers | {location}'
                                f' | {direct} direct threads | {textures} linear textures | {visits} guest block visits{gpu}')
                    print(f'{seconds}s | pid {pid} | {threads} threads | {events} events | '
                          f'{dispatches} dispatches | {backend}s backend{more}', file=sys.stderr, flush=True)

    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT) as process:
        readers = [threading.Thread(target=listen, args=(pipe, guest))
                   for pipe, guest in [(process.stdout, True), (process.stderr, False)]]
        for thread in readers:
            thread.start()
        try:
            code = process.wait(timeout=timeout+120)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            for thread in readers:
                thread.join()
    return code, bytes(console)


def run(opts):
    check(1 <= opts.timeout <= 86400 and 0 <= opts.progress <= 3600, 'invalid timeout or progress interval')
    check(0 <= opts.compute_cache_size <= 256, 'invalid compute cache size')
    check(not opts.replay_compute or (opts.benchmark and opts.save is not None),
          'compute replay requires --benchmark and --save')
    check(opts.replay_compute or not opts.replay_records, 'replay records need --replay-compute')
    check(opts.replay_compute or not (opts.capture_replay or opts.capture_replay_prefixes),
          'replay capture requires --replay-compute')
    if opts.replay_mib is not None:
        check(opts.replay_compute and 1 <= opts.replay_mib <= 1024, 'invalid replay budget or missing selector')
    for capture_dir in (opts.capture_readbacks, opts.capture_replay, opts.capture_replay_prefixes):
        if capture_dir is None:
            continue
        check(opts.save is not None, 'readback capture requires --save')
        destination = capture_dir.resolve()
        check(not opts.save.resolve().is_relative_to(destination)
              and not destination.is_relative_to(opts.save.resolve()), 'choose separate capture and report locations')
    root = opts.app.resolve(strict=True)/'Contents'
    version = plistlib.loads((root/'Info.plist').read_bytes())['CFBundleShortVersionString']
    verify_inputs(root, version)
    if opts.save:
        dest = opts.save.resolve()
        check(dest.suffix == '.json' and not any(p.suffix.lower() == '.app' for p in dest.parents)
              and not opts.save.is_symlink() and not dest.exists(),
              'choose a new JSON output file outside application bundles')
    with tempfile.TemporaryDirectory() as td:
        report = Path(td)/'execution.json'
        args = [sys.executable, '-I', '-B', str(ROOT/'congeal.py'), 'run',
                '--cli', '--gpu', opts.gpu, '--checkpoints',
                '--compute-cache-size', str(opts.compute_cache_size),
                *(['--engine', str(opts.engine.resolve())] if opts.engine else []),
                *(['--backend', str(opts.backend.resolve())] if opts.backend else []),
                *(['--native-imports'] if opts.native_imports else []),
                *(['--profile-blocks'] if opts.profile_blocks else []),
                *(['--high-qos'] if opts.high_qos else []),
                *(['--prefer-performance-cores'] if opts.prefer_performance_cores else []),
                *(['--inherit-linear-storage'] if opts.inherit_linear_storage else []),
                *(['--digest-readbacks'] if opts.digest_readbacks else []),
                *(['--digest-transfers'] if opts.digest_transfers else []),
                *(['--capture-readbacks', str(opts.capture_readbacks)] if opts.capture_readbacks else []),
                *(arg for key in opts.replay_compute for arg in ('--replay-compute', key)),
                '--replay-matches', str(opts.replay_matches),
                *(['--replay-records'] if opts.replay_records else []),
                *(['--replay-mib', str(opts.replay_mib)] if opts.replay_mib is not None else []),
                *(['--capture-replay', str(opts.capture_replay)] if opts.capture_replay else []),
                *(['--capture-replay-prefixes', str(opts.capture_replay_prefixes)] if opts.capture_replay_prefixes else []),
                *(['--digest-records'] if opts.digest_records else []),
                *(['--grid-runs'] if opts.grid_runs else []),
                '--timeout', str(opts.timeout), '--progress', str(opts.progress),
                '--report', str(report), str(root.parent), '--']
        args.extend(['--gpu', 'Metal'] if opts.benchmark else ['--gpu-list'])
        code, output = capture(args, version, opts.timeout, opts.progress)
        check(report.is_file(), 'no launcher report')
        data = json.loads(report.read_text(encoding='utf-8'))
    verify_inputs(root, version)
    details = summarize(version, data, output, opts.benchmark)
    check(('highQoS' in data) == opts.high_qos, 'inconsistent CPU QoS preference')
    check(data.get('cpuPlacement', {}).get('requested', False) is opts.prefer_performance_cores,
          'inconsistent CPU preference')
    check(all(p.get('nativeImports') is opts.native_imports for p in data['processes']
              if p.get('enteredMain')), 'inconsistent import bridge')
    check(all(p.get('computeCacheSize') == opts.compute_cache_size for p in data['processes']
              if p.get('enteredMain')), 'inconsistent compute cache capacity')
    check(all(p.get('inheritLinearStorage') is opts.inherit_linear_storage for p in data['processes']
              if p.get('enteredMain')), 'inconsistent linear texture policy')
    check(data.get('status') != 'guest-exited' or data.get('exitCode') == code,
          'inconsistent exit codes')
    print(json.dumps(details, indent=2))
    if data.get('stop'):
        stop = data['stop']
        print('Guest stop', stop['kind'], stop.get('symbol', stop.get('lastSelector', '')),
              stop.get('operation', ''), stop.get('line', ''))
    if opts.save:
        opts.save.parent.mkdir(exist_ok=True, parents=True)
        with opts.save.open('x', encoding='utf-8') as out:
            json.dump(dict(check=details, execution=data, sha256=INPUTS[version]), out,
                      indent=None if opts.grid_runs else 2)
            out.write('\n')
    if not details['exitPropagated'] or details['outcome'] == 'incomplete':
        return 1
    return 0 if details['cleanExit'] or details['outcome'] == 'workloads-complete-offline' else 1


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('app', type=Path)
    p.add_argument('--gpu', default='')
    p.add_argument('--engine', type=Path, help='trusted directory containing an alternate unicorn.dll')
    p.add_argument('--backend', type=Path, help='trusted Congeal Vulkan DLL')
    p.add_argument('--benchmark', action='store_true', help='run the Metal workloads, offline')
    p.add_argument('--digest-readbacks', action='store_true', help='hash managed buffer readbacks')
    p.add_argument('--digest-transfers', action='store_true', help='hash individual managed transfers')
    p.add_argument('--capture-readbacks', type=Path, metavar='NEW_DIR', help='save small private readbacks locally')
    p.add_argument('--replay-compute', action='append', default=[], metavar='N_OR_SHA256',
                   help='repeat a GPU submission on cloned inputs for local comparison')
    p.add_argument('--capture-replay', type=Path, metavar='NEW_DIR', help='save differing small replay outputs locally')
    p.add_argument('--capture-replay-prefixes', type=Path, metavar='NEW_DIR',
                   help='save original and repeat prefixes for bounded mismatches locally')
    p.add_argument('--replay-records', action='store_true', help='test GPU replay differences for permutations')
    p.add_argument('--replay-mib', type=int, help='per-submission buffer clone limit, 1 to 1024 MiB')
    p.add_argument('--replay-matches', type=int, default=1, help='matches per function digest per process')
    p.add_argument('--digest-records', action='store_true', help='also hash sorted records in small readbacks')
    p.add_argument('--grid-runs', action='store_true', help='also record bounded compute grid dimensions')
    p.add_argument('--native-imports', action='store_true', help='use the optional native import bridge')
    p.add_argument('--profile-blocks', action='store_true', help='sample guest ARM64 block offsets')
    p.add_argument('--high-qos', action='store_true', help='request Windows HighQoS during emulation')
    p.add_argument('--prefer-performance-cores', action='store_true', help='prefer high-performance CPUs on Windows')
    p.add_argument('--compute-cache-size', type=int, default=0, help='idle pipeline capacity per guest (0 to 256)')
    p.add_argument('--inherit-linear-storage', action='store_true',
                   help='allow a shared linear texture request to inherit managed buffer storage')
    p.add_argument('--timeout', type=int, default=10800)
    p.add_argument('--progress', type=int, default=0, help='report safe milestones to stderr every N seconds')
    p.add_argument('--save', type=Path, help='create a new local JSON report')
    try:
        raise SystemExit(run(p.parse_args()))
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as e:
        print('FAIL', str(e) if type(e) is ValueError else type(e).__name__, file=sys.stderr)
        raise SystemExit(1)
