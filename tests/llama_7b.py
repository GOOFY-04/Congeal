"""Check greedy Qwen 2.5 7B generation on ARM64 Metal and native Windows Vulkan."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'tests'), str(ROOT/'tools')]
import llama_windows as reference  # noqa: E402
from llama_release import QWEN7, check, digest, options, prepare  # noqa: E402

PROMPT = 'Count from one to twenty in words, separated by commas.'
PARAMS = ['-v', '-p', PROMPT, '-n', '16', '-ngl', '99', '-t', '1', '--temp', '0',
          '--seed', '42', '--no-warmup', '-fa', 'off', '-c', '128', '--single-turn']


def execute(command, folder, env, opts, name):
    with (opts.out/(name+'.log')).open('xb') as log, (opts.out/(name+'.txt')).open('xb') as output:
        run = subprocess.run(command, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=output,
                             stderr=log, timeout=opts.timeout+30)
        check(run.returncode == 0, name+' failed, see local log')


def windows(opts, env, device):
    with tempfile.TemporaryDirectory(dir=opts.out) as work:
        folder = Path(work).resolve()
        reference.unpack(opts.windows, folder)
        with zipfile.ZipFile(opts.windows) as source:
            for leaf in ('llama-completion.exe', 'llama-completion-impl.dll'):
                with (folder/leaf).open('xb') as f:
                    f.write(source.read(leaf))
        tool = str(folder/'llama-completion.exe')
        devices = subprocess.run([tool, '--list-devices'], cwd=folder, env=env,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 timeout=60, check=True).stdout.decode('utf8')
        adapter = reference.select_adapter(devices, device)
        cmd = [tool, '-dev', adapter, '-m', str(opts.model.resolve()), '--load-mode', 'none',
               '--lazy-mode', 'off', '--no-repack', *PARAMS]
        execute(cmd, folder, env, opts, 'native')


def answer(log, device, metal):
    text = log.read_text(encoding='utf8')
    generated = log.with_suffix('.txt').read_text(encoding='utf8')
    check(set(re.findall(r'offloaded (\d+/\d+) layers to GPU', text)) == {'29/29'},
          'incomplete or unexpected GPU offload')
    locations = set(re.findall(r'using device (MTL\d+|Vulkan\d+) \((.+?)\) \(', text))
    check(len(locations) == 1, 'ambiguous GPU selection')
    adapter, reported = next(iter(locations))
    check(reported == device and (adapter == 'MTL0' if metal else adapter.startswith('Vulkan')),
          'wrong accelerator')
    buffers = re.findall(r'\b(MTL\d+|Vulkan\d+) model buffer size =\s+(\d+\.\d+) MiB', text)
    check(buffers and buffers[-1] == (adapter, '4168.09'), 'wrong GPU model buffer')
    check(all(s not in text for s in ('VUID-', 'Validation Error', 'Congeal stopped')), 'execution error')
    marker = 'user\n' + PROMPT + '\nassistant\n'
    check(generated.startswith(marker) and generated.count(marker) == 1 and 'n_predict = 16,' in text
          and re.search(r'samplers time\s*=.*?/\s*36 tokens', text)
          and re.search(r'prompt eval time\s*=.*?/\s*20 tokens', text), 'unexpected chat format')
    output, sep, extra = generated.split(marker)[1].partition('\n\n')
    check(not extra.strip(), 'unexpected text after answer')
    speed = re.search(r'common_perf_print:\s+eval time\s*=[^\n]*/\s*15 runs\s*'
                      r'\(.*?,\s*([0-9.]+) tokens per second\)', text)
    check(output and sep and speed and float(speed[1]) > 0, 'incomplete decode')
    return output, float(speed[1])


def verify_matrix(p, log):
    text = log.read_text(encoding='utf8')
    check('MTLGPUFamilyApple7' in text and re.search(r'simdgroup matrix mul\.\s*=\s*true', text)
          and set(re.findall(r'loaded kernel_mul_mm_(\w+?)_f32_bci=', text)) == {'q4_K', 'q6_K', 'f16'},
          'missing SIMD-group matrix kernels')
    rows = p['dispatchDigests']
    order = [r['submission'] for r in rows]
    check(len(rows) == 80 and order == sorted(set(order)) and 0 < order[0] <= order[-1] <= p['submissions']
          and all(r['gridRuns'] and not r['unknownFunctions'] and not r['indirectGridDispatches']
                  and sum(g[0] for g in r['gridRuns']) == r['count'] for r in rows)
          and sum(r['count'] for r in rows) == p['dispatches']
          and sum(r['directInvocations'] for r in rows) == p['directInvocations'],
          'incomplete SIMD-group matrix trace')
    for key, expected in (
        ('functionSha256', '4661ab161a94fbce56c0e8e4494b52982e5505053a6c0efffb273f9d3a6712e7'),
        ('gridSha256', '21a19116290d15da5ddca70e766dcca6eb28042ed6c0e8f556684dd33b43c2e0'),
    ):
        trace = ''.join(r[key] for r in rows).encode('ascii')
        check(hashlib.sha256(trace).hexdigest() == expected, 'unexpected matrix kernel or grid sequence')


def verify(opts, hashes, report):
    family = 'Apple7' if opts.simd_matrix else 'Metal3Compute'
    pipelines, invocations = (16, 504433024) if opts.simd_matrix else (13, 1061301632)
    check(report['backend'] == 'Vulkan' and report['guestNetwork'] is False and
          report['experimentalFamily'] == family and report['guestMacOS'] == '14.0' and
          report['engineSha256'] == digest(opts.engine/'unicorn.dll') and
          report['backendSha256'] == digest(opts.backend), 'wrong launcher configuration')
    p, = report['processes']
    check(p['architecture'] == 'arm64' and p['arm64Sha256'] == hashes[0] and p['linkedSha256'] == hashes[1:]
          and p['nativeImports'] and p['initialized'] == p['initializers'] + p['libraryInitializers']
          and p['enteredMain'] and report['status'] == 'guest-exited' and p['exitCode'] == report['exitCode'] == 0
          and p['deniedNetworkCalls'] == 0 and 'stop' not in report, 'incomplete ARM64 guest')
    check(p['acceptedLibraries'] == p['mslRequests'] > 0 and p['versionFallbacks'] == p['pipelineFailures'] == 0
          and p['draws'] == p['presents'] == 0
          and p['dispatches'] > 1000 and p['computePipelines'] > 0 and p['gpuNanoseconds'] > 0
          and p['peakBufferBytes'] > 3 << 30 and p['streamedMountBytes'] > 0, 'incomplete compute workload')
    if opts.simd_matrix:
        verify_matrix(p, opts.out/'simd.log')
    else:
        check(p['simd32Accepted'] == p['simd32Queries'] > 0, 'missing SIMD32 support')
    arm, speed = answer(opts.out/'simd.log', p['device'], True)
    native, control = answer(opts.out/'native.log', p['device'], False)
    check(digest(opts.windows) == reference.WIN_ARCHIVE, 'wrong native control')
    check(arm == native and hashlib.sha256(arm.encode()).hexdigest() ==
          'c9c1c1ecadd3acc15c99d2260e8dbaa2d3fc9c5d60d0fa0bb0e7a868d0d52bc2',
          'greedy generation differs from native Vulkan or the reference')
    check(p['dispatches'] == 10368 and p['submissions'] == 96 and p['directInvocations'] == invocations
          and p['mslRequests'] == 39 and p['computePipelines'] == pipelines and
          p['gpuTimedBatches'] == p['backendBatches'] and p['peakDeviceLocalSharedBytes'] > 3 << 30,
          'incomplete Qwen 7B dispatches, shaders or GPU storage')
    return dict(schema=1, device=p['device'], simdMatrix=opts.simd_matrix, tokens=16, answerSha256=hashlib.sha256(arm.encode()).hexdigest(),
                arm64TokensPerSecond=speed, nativeTokensPerSecond=control,
                wallSeconds=report['elapsedSeconds'], gpuSeconds=p['gpuNanoseconds']/1e9,
                **{k: p[k] for k in ('mslRequests', 'dispatches', 'computePipelines', 'submissions', 'directInvocations',
                                      'peakBufferBytes', 'peakDeviceLocalSharedBytes',
                                      'peakMappedBytes', 'streamedMountBytes')})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = ROOT/'target/llama'
    parser.add_argument('--archive', type=Path, default=inputs/'llama-b13743-bin-macos-arm64.tar.gz')
    parser.add_argument('--windows', type=Path, default=inputs/'llama-b13743-bin-win-vulkan-x64.zip')
    parser.add_argument('--model', type=Path, default=inputs/QWEN7)
    parser.add_argument('--engine', type=Path, default=ROOT/'target/guest-engine/vectors')
    parser.add_argument('--backend', type=Path, default=ROOT/'target/multi-draw/release/reverse_molten.dll')
    parser.add_argument('--guest-bin', type=Path,
                        help='reuse a previously extracted guest after checking each file against the archive')
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--timeout', type=int, default=1200)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--simd-matrix', action='store_true',
                        help='select the experimental Apple 7 profile and verify the matrix kernel trace')
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    for key in ('model', 'engine', 'backend', 'out'):
        setattr(opts, key, getattr(opts, key).resolve())
    check(opts.model.name == QWEN7, 'expected Qwen 7B shard one')
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
    reuse = opts.verify_only or opts.guest_bin is not None
    opts.guest_bin = (opts.guest_bin or opts.out/'bin').resolve()
    hashes = prepare(opts.archive, opts.model, opts.guest_bin, reuse)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('LLAMA_', 'GGML_'))}
    if not opts.verify_only:
        cmd = [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'),
               *options(opts, 'simd', timeout=opts.timeout, trace=False), *PARAMS]
        cmd[cmd.index('run')+1:cmd.index('run')+1] = [
            '--progress', '60', '--report', str(opts.out/'simd.json')]
        if opts.simd_matrix:
            cmd[cmd.index('--experimental-family')+1] = '7'
            cmd[cmd.index('run')+1:cmd.index('run')+1] = ['--grid-runs', '--digest-transfers']
        execute(cmd, ROOT, dict(env, RM_LOCAL_SHARED='1'), opts, 'simd')
    report = json.loads((opts.out/'simd.json').read_bytes())
    if not opts.verify_only:
        windows(opts, env, report['processes'][0]['device'])
    print(json.dumps(verify(opts, hashes, report), indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
