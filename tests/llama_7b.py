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

PROMPTS = {16: 'Count from one to twenty in words, separated by commas.',
           64: 'Count from one to one hundred in words, separated by commas.'}
PROMPT_LENGTH = {16: 20, 64: 21}
ANSWERS = {16: 'c9c1c1ecadd3acc15c99d2260e8dbaa2d3fc9c5d60d0fa0bb0e7a868d0d52bc2',
           64: '6057dfc87ed6f243ffb17954c7c88fb92ae1e697ad19de7a373e08efd1cd60d7'}
INVOCATIONS = {16: (1061301632, 504433024), 64: (2628889600, 2044012544)}
MATRIX_TRACE = {
    16: ('4661ab161a94fbce56c0e8e4494b52982e5505053a6c0efffb273f9d3a6712e7',
         '21a19116290d15da5ddca70e766dcca6eb28042ed6c0e8f556684dd33b43c2e0'),
    64: ('75a4f9394e1a6bf9bb888e226aea7da82ec42c4dcf4fa9db8b98ea40afbcb16d',
         '55a12892824c5617fc2bb0bfab789e7a2f852430413742e77b8b28b11e067fba'),
}


# Each full function identity includes the requested language version.
# The source key excludes only that field. Both the source key and the
# launch geometry must agree with the original MSL 2.3 control.
MATRIX_SOURCE = {
    16: 'bba863cba7e71d41225741dffea5b1feb71305cd23c589a0e66e33e7755f1a8e',
    64: '915e2e0ef00c7248bd371f2887739f7e6fa5e020f2d325c07b9fa3faee4b13a7',
}
MATRIX_FUNCTIONS = {
    '2.3': {n: v[0] for n, v in MATRIX_TRACE.items()},
    '3.0': {
        16: '35a305eb36c48fe6415d68b3f6bd561000c510bb6b8af50caa37dc8b9d44119c',
        64: '5b4db40777ab89f2af0543662dbc1ffb45b5429477b4b2a04802521a8d5d8e05',
    },
    '3.1': {
        16: '2257078d369d96aabdb519c92954347ee9f0b9319bf018d9af86d43a00f9c653',
        64: '6f406159cf1b22872caf31734daa7d203e3cf3966a890ed18a6e694d19e6c4e4',
    },
}


# A cross-dialect check covering every recorded submission field besides
# the separately pinned versioned function identity. Include the complete
# run-length encoded grids, group shapes, resource slots and inline data.
MATRIX_SCHEDULE = {
    16: 'e0bb5cf73d11ffa45590fde45ea30d8d49935c6056ae0242d089a2e953b638b0',
    64: 'f54e0543ea3c5a9430663c8907443df438a26fa7ba10cbcb711279d36285924d',
}


BF16_FUNCTIONS = {
    16: '1cec197e46ec200718f6d3a85158e6ec8b4e3e8562199f1ed91329c26f4579c2',
    64: '0a267d0c2ecf64fec8a02eaa1cf01081d12f7ad419c6176548de35b03d5415ca',
}
BF16_SOURCE = {
    16: 'aa9de14300db6d92b8688eac3fdf7b8b2c363e3831892f722265e610a32a204c',
    64: '052b19edb7073009558d4dd55e7d5b7b0ad69d1488751ee692f69af992b1807e',
}
BF16_SCHEDULE = {
    16: '0be8e2d3ab91a0118ae8795cf316375f02095f669848842ac071d5f51b05600f',
    64: '42782cdefb757205deac9b0c25aacf5e61a10a36a5373c5e7f6200b9ab5a2377',
}


def schedule_digest(rows):
    schedule = [{k: v for k, v in row.items() if k != 'functionSha256'} for row in rows]
    payload = json.dumps(schedule, separators=(',', ':'), sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode('ascii')).hexdigest()


def verify_schedule(rows, tokens, bf16=False):
    key = schedule_digest(rows)
    check(key == (BF16_SCHEDULE if bf16 else MATRIX_SCHEDULE)[tokens], 'unexpected cross-dialect matrix schedule')
    return key


def check_trace(rows, tokens, version, bf16=False):
    check(not bf16 or version == '3.1', 'unexpected BF16 shader version')
    functions = BF16_FUNCTIONS if bf16 else MATRIX_FUNCTIONS[version]
    checks = {'functionSha256': functions[tokens], 'gridSha256': MATRIX_TRACE[tokens][1]}
    # Retain offline verification of earlier 2.3 reports which recorded
    # the full function identity but no separate source key.
    if version != '2.3' or any('sourceFunctionSha256' in row for row in rows):
        checks['sourceFunctionSha256'] = (BF16_SOURCE if bf16 else MATRIX_SOURCE)[tokens]
    for key, expected in checks.items():
        items = [row.get(key) for row in rows]
        check(all(isinstance(v, str) and re.fullmatch('[a-f0-9]{64}', v) for v in items),
              'missing or invalid matrix trace field ' + key)
        trace = ''.join(items).encode('ascii')
        check(hashlib.sha256(trace).hexdigest() == expected, 'unexpected matrix trace for ' + key)


def params(tokens, bf16=False):
    cache = ['--cache-type-k', 'bf16', '--cache-type-v', 'bf16'] if bf16 else []
    return [*cache, '-v', '-p', PROMPTS[tokens], '-n', str(tokens), '-ngl', '99', '-t', '1', '--temp', '0',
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
               '--lazy-mode', 'off', '--no-repack', *params(opts.tokens, opts.bf16_kv)]
        execute(cmd, folder, env, opts, 'native')


def check_bf16(text, metal, adapter):
    formats = re.findall(r'llama_kv_cache: size =.*?K \((\w+)\):\s*7\.00 MiB, V \((\w+)\):\s*7\.00 MiB', text)
    owners = re.findall(r'llama_kv_cache:\s+(\S+) KV buffer size =\s+(\d+\.\d+) MiB', text)
    check(set(formats) == {('bf16', 'bf16')} and owners and owners[-1] == (adapter, '14.00'),
          'expected BF16 keys and values on selected GPU')
    if metal:
        check(re.search(r'has bfloat\s*=\s*true', text)
              and re.search(r'loaded kernel_set_rows_f32_i64_bf16\b', text)
              and {int(v) for v in re.findall(r'loaded kernel_mul_mv_bf16_f32_4_nsg=(\d+)_', text)} == {1, 2},
              'missing BF16 KV write or decode kernels')


def answer(log, device, metal, tokens, bf16=False):
    text = log.read_text(encoding='utf8')
    generated = log.with_suffix('.txt').read_text(encoding='utf8')
    check(set(re.findall(r'offloaded (\d+/\d+) layers to GPU', text)) == {'29/29'},
          'incomplete or unexpected GPU offload')
    locations = set(re.findall(r'using device (MTL\d+|Vulkan\d+) \((.+?)\) \(', text))
    check(len(locations) == 1, 'ambiguous GPU selection')
    adapter, reported = next(iter(locations))
    check(reported == device and (adapter == 'MTL0' if metal else adapter.startswith('Vulkan')),
          'wrong accelerator')
    if bf16:
        check_bf16(text, metal, adapter)
    buffers = re.findall(r'\b(MTL\d+|Vulkan\d+) model buffer size =\s+(\d+\.\d+) MiB', text)
    check(buffers and buffers[-1] == (adapter, '4168.09'), 'wrong GPU model buffer')
    check(all(s not in text for s in ('VUID-', 'Validation Error', 'Congeal stopped')), 'execution error')
    marker = 'user\n' + PROMPTS[tokens] + '\nassistant\n'
    prompt = PROMPT_LENGTH[tokens]
    check(generated.startswith(marker) and generated.count(marker) == 1 and f'n_predict = {tokens},' in text
          and re.search(rf'samplers time\s*=.*?/\s*{prompt+tokens} tokens', text)
          and re.search(rf'prompt eval time\s*=.*?/\s*{prompt} tokens', text), 'unexpected chat format')
    output, sep, extra = generated.split(marker)[1].partition('\n\n')
    check(not extra.strip(), 'unexpected text after answer')
    speed = re.search(rf'common_perf_print:\s+eval time\s*=[^\n]*/\s*{tokens-1} runs\s*'
                      r'\(.*?,\s*([0-9.]+) tokens per second\)', text)
    check(output and sep and speed and float(speed[1]) > 0, 'incomplete decode')
    return output, float(speed[1])


def verify_matrix(p, log, tokens, timing_only, version, bf16=False):
    text = log.read_text(encoding='utf8')
    kernels = {'q4_K', 'q6_K', 'bf16' if bf16 else 'f16'}
    check('MTLGPUFamilyApple7' in text and re.search(r'simdgroup matrix mul\.\s*=\s*true', text)
          and set(re.findall(r'loaded kernel_mul_mm_(\w+?)_f32_bci=', text)) == kernels,
          'missing SIMD-group matrix kernels')
    if timing_only:
        return
    rows = p.get('dispatchDigests', [])
    order = [r['submission'] for r in rows]
    check(len(rows) == 5*tokens and not p.get('dispatchDigestsTruncated')
          and order == sorted(set(order)) and 0 < order[0] <= order[-1] <= p['submissions']
          and all(r['gridRuns'] and not r['unknownFunctions'] and not r['indirectGridDispatches']
                  and sum(g[0] for g in r['gridRuns']) == r['count'] for r in rows)
          and sum(r['count'] for r in rows) == p['dispatches']
          and sum(r['directInvocations'] for r in rows) == p['directInvocations'],
          'incomplete SIMD-group matrix trace')
    check_trace(rows, tokens, version, bf16)
    if version != '2.3' or any('sourceFunctionSha256' in row for row in rows):
        check(p.get('transferDigests') == [] and p.get('transferDigestsTruncated') is False,
              'unexpected transfers in matrix run')
        return verify_schedule(rows, tokens, bf16)


def metal_options(opts):
    check(bool(opts.metal_manifest) == bool(opts.manifest_sha256) == bool(opts.msl_default),
          'supply --metal-manifest, --manifest-sha256 and --msl-default together')
    if not opts.msl_default:
        return []
    from build_llama_metal import requests
    from metal_manifest import load
    manifest = opts.metal_manifest.resolve(strict=True)
    entries, _ = requests(opts.archive, opts.msl_default, bf16=opts.bf16_kv)
    cache = load(manifest, opts.manifest_sha256, allow_archive=False, guest_macos='14.0')
    check(cache.keys() == entries.keys(), 'unexpected llama.cpp Metal library requests')
    for key, (spec, _) in entries.items():
        check((len(cache[key]) == 96) == spec.get('empty', False), 'unexpected empty Metal library')
    return ['--metal-manifest', str(manifest), '--manifest-sha256', opts.manifest_sha256,
            '--msl-default', opts.msl_default]


def verify(opts, hashes, report):
    family = 'Apple7' if opts.simd_matrix else 'Metal3Compute'
    tokens = opts.tokens
    pipelines = 16 if opts.simd_matrix else 13
    invocations = INVOCATIONS[tokens][int(opts.simd_matrix)]
    check(report['backend'] == 'Vulkan' and report['guestNetwork'] is False and
          report['experimentalFamily'] == family and report['guestMacOS'] == '14.0' and
          report['engineSha256'] == digest(opts.engine/'unicorn.dll') and
          report['backendSha256'] == digest(opts.backend), 'wrong launcher configuration')
    p, = report['processes']
    check(report.get('defaultMSL') == opts.msl_default and not p['manifestMisses'],
          'wrong default MSL version or incomplete manifest')
    if opts.msl_default:
        check(report.get('metalManifestSha256') == opts.manifest_sha256.lower() and
              p['manifestHits'] == 39, 'expected all requests from the exact offline manifest')
    else:
        check('metalManifestSha256' not in report and not p['manifestHits'], 'unexpected Metal manifest')
    check(p['architecture'] == 'arm64' and p['arm64Sha256'] == hashes[0] and p['linkedSha256'] == hashes[1:]
          and p['nativeImports'] and p['initialized'] == p['initializers'] + p['libraryInitializers']
          and p['enteredMain'] and report['status'] == 'guest-exited' and p['exitCode'] == report['exitCode'] == 0
          and p['deniedNetworkCalls'] == 0 and 'stop' not in report, 'incomplete ARM64 guest')
    check(p['acceptedLibraries'] == p['mslRequests'] > 0 and p['versionFallbacks'] == p['pipelineFailures'] == 0
          and p['draws'] == p['presents'] == 0
          and p['dispatches'] > 1000 and p['computePipelines'] > 0 and p['gpuNanoseconds'] > 0
          and p['peakBufferBytes'] > 3 << 30 and p['streamedMountBytes'] > 0, 'incomplete compute workload')
    if opts.timing_only or not opts.simd_matrix:
        check('dispatchDigests' not in p and 'transferDigests' not in p, 'unexpected trace in timing run')
    schedule = None
    if opts.simd_matrix:
        schedule = verify_matrix(p, opts.out/'simd.log', tokens, opts.timing_only,
                                 opts.msl_default or '2.3', opts.bf16_kv)
    else:
        check(p['simd32Accepted'] == p['simd32Queries'] > 0, 'missing SIMD32 support')
    arm, speed = answer(opts.out/'simd.log', p['device'], True, tokens, opts.bf16_kv)
    native, control = answer(opts.out/'native.log', p['device'], False, tokens, opts.bf16_kv)
    check(digest(opts.windows) == reference.WIN_ARCHIVE, 'wrong native control')
    check(arm == native and hashlib.sha256(arm.encode()).hexdigest() == ANSWERS[tokens],
          'greedy generation differs from native Vulkan or the reference')
    check(p['dispatches'] == 648*tokens and p['submissions'] == 6*tokens and p['directInvocations'] == invocations
          and p['mslRequests'] == 39 and p['computePipelines'] == pipelines and
          p['gpuTimedBatches'] == p['backendBatches'] == p['submissions'] and
          p['mslVersions'] == {opts.msl_default or '2.3': 39} and p['peakDeviceLocalSharedBytes'] > 3 << 30,
          'incomplete Qwen 7B dispatches, shaders or GPU storage')
    extra = (dict(msl=opts.msl_default, manifestSha256=opts.manifest_sha256.lower(),
                  manifestHits=p['manifestHits'], emptyTensorLibraries=2) if opts.msl_default else {})
    if opts.bf16_kv:
        extra.update(kvCache='bf16', weights='Q4_K_M')
    if schedule is not None:
        extra.update(scheduleSha256=schedule, tracedSubmissions=len(p['dispatchDigests']))
    return dict(schema=1, device=p['device'], simdMatrix=opts.simd_matrix, tokens=tokens, **extra,
                promptTokens=PROMPT_LENGTH[tokens], traced='dispatchDigests' in p,
                answerSha256=hashlib.sha256(arm.encode()).hexdigest(),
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
    parser.add_argument('--tokens', type=int, choices=(16, 64), default=16,
                        help='select the short or sustained pinned greedy prompt')
    parser.add_argument('--timing-only', action='store_true',
                        help='disable matrix tracing for timing while still checking kernels, totals and both answers')
    parser.add_argument('--simd-matrix', action='store_true',
                        help='select the experimental Apple 7 profile and verify the matrix kernel trace')
    parser.add_argument('--bf16-kv', action='store_true', help='use a BF16 KV cache on both devices (MSL 3.1 matrix)')
    parser.add_argument('--msl-default', choices=('3.0', '3.1'), help='requires a pinned Xcode manifest')
    parser.add_argument('--metal-manifest', type=Path)
    parser.add_argument('--manifest-sha256')
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    check(not opts.bf16_kv or (opts.simd_matrix and opts.msl_default == '3.1'),
          'BF16 KV requires an MSL 3.1 BF16 manifest and --simd-matrix')
    for key in ('model', 'engine', 'backend', 'out'):
        setattr(opts, key, getattr(opts, key).resolve())
    check(opts.model.name == QWEN7, 'expected Qwen 7B shard one')
    compiler = metal_options(opts)
    if not opts.verify_only:
        opts.out.mkdir(parents=True, exist_ok=False)
    reuse = opts.verify_only or opts.guest_bin is not None
    opts.guest_bin = (opts.guest_bin or opts.out/'bin').resolve()
    hashes = prepare(opts.archive, opts.model, opts.guest_bin, reuse)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('LLAMA_', 'GGML_'))}
    if not opts.verify_only:
        cmd = [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'),
               *options(opts, 'simd', timeout=opts.timeout, trace=False, bf16=opts.bf16_kv),
               *params(opts.tokens, opts.bf16_kv)]
        cmd[cmd.index('run')+1:cmd.index('run')+1] = [
            *compiler, '--progress', '60', '--report', str(opts.out/'simd.json')]
        if opts.simd_matrix:
            cmd[cmd.index('--experimental-family')+1] = '7'
            if not opts.timing_only:
                cmd[cmd.index('run')+1:cmd.index('run')+1] = ['--grid-runs', '--digest-transfers']
        execute(cmd, ROOT, dict(env, RM_LOCAL_SHARED='1'), opts, 'simd')
    report = json.loads((opts.out/'simd.json').read_bytes())
    if not opts.verify_only:
        windows(opts, env, report['processes'][0]['device'])
    print(json.dumps(verify(opts, hashes, report), indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
