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

CHINESE = '请从一数到一百，用中文数字书写，每个数字之间用顿号分隔。只输出数字和顿号。'
PROMPTS = {16: 'Count from one to twenty in words, separated by commas.',
           64: 'Count from one to one hundred in words, separated by commas.',
           128: CHINESE, 320: CHINESE}
PROMPT_LENGTH = {16: 20, 64: 21, 128: 36, 320: 36}
CONTEXT = {16: 128, 64: 128, 128: 256, 320: 512}
# The full sequence finishes with a sampled end token before its cap.
GENERATED = {16: 16, 64: 64, 128: 128, 320: 270}
ANSWERS = {16: 'c9c1c1ecadd3acc15c99d2260e8dbaa2d3fc9c5d60d0fa0bb0e7a868d0d52bc2',
           64: '6057dfc87ed6f243ffb17954c7c88fb92ae1e697ad19de7a373e08efd1cd60d7',
           128: 'a2d834ad7ea154fa0f2d0ea5ef61845d56a814de48093abdb11e8c6f6684e1a1',
           320: 'e349226d6476662707caf6275a36f5c2e263b4fdbd90324e61b545e2fbbad432'}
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


# Exact MSL 3.1 attention controls, keyed by (BF16 KV, token cap).
# Ordered dispatch grids, specialized functions, source functions and
# the rest of the full submission schedule are checked independently.
FLASH_INVOCATIONS = {16: 427498880, 64: 1729720832, 128: 3478930816, 320: 7329171072}
FLASH_TRACE = {
    (False, 16): (
        'eac0c97bfef5acf83a84944fa61006d374db9eb09198d9ae6d81fdab9f504df4',
        'c002ebd108553ae5da14931699a640d4998de572b706dda4a83e5ef6e2fb82d8',
        '83e78602c22974f14339dc4e63411c6dfc3cbf03945fcc0d430fcfaa07198564',
        'b7d0f4bfe1e7671eba3adc57a2e746dadffa4c1153498baff4cd7522b79a8e53',
    ),
    (False, 64): (
        'e24be0ba2efd6c90c527b0fb37f4c41f3f6d839c38f3cdaeb8d818e617544edc',
        '770608a8a5f77a83c1042b37167cf8d38419cc1fb5ef4ab8901e29be86d14700',
        'c6a830f00c25db92d33f2109f7902e350875bb433a5160b0dcae9bd7109a6a00',
        '4c42d820aba898b4d62f8117809c369c0e4b35fba8b290c136e679a848fc40c9',
    ),
    (False, 128): (
        '7a74a809fba46fdc389b3882b9b20fdc19ac50e4c5b696a68d522f7b3839d5c5',
        'fc8b6476b340037a36cfc71f5b17dec40c4ae9125c4dbb9d49f651107c4a333e',
        '8c0e71dc1ba34aa242de1b0a51ecd2fec40c062d356d0807c7b0dddd97ecf3e1',
        '49a397ad575a5a47e02d98470ba3b4649b0373c150e7777b6abd5bb4c2564618',
    ),
    (False, 320): (
        '9a5b67fc318678e65d00d38c2edcd72c8a5150988a0f182e6e13b32908f8d9eb',
        '60a6d8aebba835a26d7628cc475abacd756a1680a48f8249900441ea39e11eda',
        '7acf1fd83497c7cdb148609f340cb073452b2ba2c120f87110dfa3fddcc5453c',
        '72161cc67f5dcd94c5785e5178069b12da9c5f53580675dae92e088a974a4dae',
    ),
    (True, 16): (
        'eac0c97bfef5acf83a84944fa61006d374db9eb09198d9ae6d81fdab9f504df4',
        '1d974eb5bd434a893022fcf9cbac194b3e473edd22798111a84c64b3158ff068',
        'af5ef676a41c131b09f3d826bd9dab3584f50546c7ad3c590a5c6c08138d2be4',
        'f9c84f4d0df3aae0bbf2716fcf01a528eaeb1f014cf85e3e4ac911d54944c76f',
    ),
    (True, 64): (
        'e24be0ba2efd6c90c527b0fb37f4c41f3f6d839c38f3cdaeb8d818e617544edc',
        '3bc0a991992f0580a32c93e95c523ffb2cb3eab07022b7cc37b77f643ffe6044',
        '48cf58081d816eb25ed20c7c73c1a992483edb2279a85cedc82e08de5bbee1b3',
        'e84e5ece98ae34eca70c085846361da672dbaad7c7e5ce7354b0def154f7f45a',
    ),
    (True, 128): (
        '7a74a809fba46fdc389b3882b9b20fdc19ac50e4c5b696a68d522f7b3839d5c5',
        'd60ee095a87eff7af57f477b1d9a4e10d18564d4ec913e766bce8698ad8f6aa0',
        'ebe227b170290242aeadc34c6f97a2d7334246338359bd9f44450590de57ff02',
        'a4f10a0de27418f4a80dbb096fd984e715f7e48a4dad87717754ae2a02006101',
    ),
    (True, 320): (
        '9a5b67fc318678e65d00d38c2edcd72c8a5150988a0f182e6e13b32908f8d9eb',
        'c38508365e68ac1ae8341f913fd136e7397c2f334a1deb760fd88dbfe33fd41e',
        'b4bed7f60dc962ff8bb8aa57540aa338ee1106ff3cd0187ca63339802217c960',
        'b23a403851165a43c5820e8f53b01bb569065d193f836999ad78a14a5557be3e',
    ),
}


def schedule_digest(rows):
    schedule = [{k: v for k, v in row.items() if k != 'functionSha256'} for row in rows]
    payload = json.dumps(schedule, separators=(',', ':'), sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode('ascii')).hexdigest()


def verify_schedule(rows, tokens, bf16=False, flash=False):
    key = schedule_digest(rows)
    if flash:
        check(key == FLASH_TRACE[bf16, tokens][3], 'unexpected Flash Attention schedule')
    else:
        check(key == (BF16_SCHEDULE if bf16 else MATRIX_SCHEDULE)[tokens], 'unexpected cross-dialect matrix schedule')
    return key


def check_trace(rows, tokens, version, bf16=False, flash=False):
    if flash:
        check(version == '3.1', 'unexpected Flash Attention language')
        fields = ('gridSha256', 'functionSha256', 'sourceFunctionSha256')
        return check_trace_hashes(rows, dict(zip(fields, FLASH_TRACE[bf16, tokens][:3], strict=True)))
    check(not bf16 or version == '3.1', 'unexpected BF16 shader version')
    functions = BF16_FUNCTIONS if bf16 else MATRIX_FUNCTIONS[version]
    checks = {'functionSha256': functions[tokens], 'gridSha256': MATRIX_TRACE[tokens][1]}
    # Retain offline verification of earlier 2.3 reports which recorded
    # the full function identity but no separate source key.
    if version != '2.3' or any('sourceFunctionSha256' in row for row in rows):
        checks['sourceFunctionSha256'] = (BF16_SOURCE if bf16 else MATRIX_SOURCE)[tokens]
    check_trace_hashes(rows, checks)


def check_trace_hashes(rows, checks):
    for key, expected in checks.items():
        items = [row.get(key) for row in rows]
        check(all(isinstance(v, str) and re.fullmatch('[a-f0-9]{64}', v) for v in items),
              'missing or invalid matrix trace field ' + key)
        trace = ''.join(items).encode('ascii')
        check(hashlib.sha256(trace).hexdigest() == expected, 'unexpected matrix trace for ' + key)


def params(tokens, bf16=False, flash=False):
    cache = ['--cache-type-k', 'bf16', '--cache-type-v', 'bf16'] if bf16 else []
    return [*cache, '-v', '-p', PROMPTS[tokens], '-n', str(tokens), '-ngl', '99', '-t', '1', '--temp', '0',
            '--seed', '42', '--no-warmup', '-fa', 'on' if flash else 'off',
            '-c', str(CONTEXT[tokens]), '--single-turn']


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
               '--lazy-mode', 'off', '--no-repack', *params(opts.tokens, opts.bf16_kv, opts.flash_attention)]
        execute(cmd, folder, env, opts, 'native')


def check_cache(text, adapter, bf16, cells=256):
    fmt = 'bf16' if bf16 else 'f16'
    half = {256: '7.00', 512: '14.00'}[cells]
    size = {256: '14.00', 512: '28.00'}[cells]
    formats = re.findall(r'llama_kv_cache: size =.*?K \((\w+)\):\s*(\S+) MiB, V \((\w+)\):\s*(\S+) MiB', text)
    owners = re.findall(r'llama_kv_cache:\s+(\S+) KV buffer size =\s+(\S+) MiB', text)
    check(set(formats) == {(fmt, half, fmt, half)} and owners and owners[-1] == (adapter, size)
          and all(item == (adapter, '0.00') for item in owners[:-1]),
          f'expected {fmt.upper()} keys and values on selected GPU')


def flash_kernels(bf16=False):
    fmt = 'bf16' if bf16 else 'f16'
    return {
        'kernel_flash_attn_ext_blk_nqptg=8_ncpsg=64',
        f'kernel_flash_attn_ext_{fmt}_dk128_dv128_mask=1_sinks=0_bias=0_scap=0_kvpad=0_bcm=1_ns10=512_ns20=512_nsg=4',
        f'kernel_flash_attn_ext_vec_{fmt}_dk128_dv128_mask=1_sink=0_bias=0_scap=0_kvpad=0_sparse=0_rows=0_ns10=512_ns20=512_nsg=1_nwg=32',
        'kernel_flash_attn_ext_vec_reduce_dv=128_nwg=32',
    }


def check_flash(text, metal, adapter, bf16=False, cells=256):
    check(set(re.findall(r'llama_context: flash_attn\s*=\s*(\w+)', text)) == {'enabled'},
          'Flash Attention was disabled or unavailable')
    if metal:
        actual = re.findall(r'loaded (kernel_flash_attn_\S+)', text)
        check(len(actual) == 4 and set(actual) == flash_kernels(bf16),
              'wrong Flash Attention pipelines')
    check_cache(text, adapter, bf16, cells)
    if metal:
        cache_type = 'bf16' if bf16 else 'f16'
        check(re.search(r'loaded kernel_set_rows_f32_i64_' + cache_type + r'\b', text)
              and (not bf16 or re.search(r'has bfloat\s*=\s*true', text)),
              'missing Flash Attention cache operations')


def check_bf16(text, metal, adapter):
    check_cache(text, adapter, True)
    if metal:
        check(re.search(r'has bfloat\s*=\s*true', text)
              and re.search(r'loaded kernel_set_rows_f32_i64_bf16\b', text)
              and {int(v) for v in re.findall(r'loaded kernel_mul_mv_bf16_f32_4_nsg=(\d+)_', text)} == {1, 2},
              'missing BF16 KV write or decode kernels')


def answer(log, device, metal, tokens, bf16=False, flash=False):
    text = log.read_text(encoding='utf8')
    generated = log.with_suffix('.txt').read_text(encoding='utf8')
    check(set(re.findall(r'offloaded (\d+/\d+) layers to GPU', text)) == {'29/29'},
          'incomplete or unexpected GPU offload')
    locations = set(re.findall(r'using device (MTL\d+|Vulkan\d+) \((.+?)\) \(', text))
    check(len(locations) == 1, 'ambiguous GPU selection')
    adapter, reported = next(iter(locations))
    check(reported == device and (adapter == 'MTL0' if metal else adapter.startswith('Vulkan')),
          'wrong accelerator')
    if flash:
        check_flash(text, metal, adapter, bf16, max(256, CONTEXT[tokens]))
    else:
        check(set(re.findall(r'llama_context: flash_attn\s*=\s*(\w+)', text)) == {'disabled'},
              'unexpected or unreported Flash Attention setting')
        if bf16:
            check_bf16(text, metal, adapter)
        else:
            check_cache(text, adapter, False)
    buffers = re.findall(r'\b(MTL\d+|Vulkan\d+) model buffer size =\s+(\d+\.\d+) MiB', text)
    check(buffers and buffers[-1] == (adapter, '4168.09'), 'wrong GPU model buffer')
    check(all(s not in text for s in ('VUID-', 'Validation Error', 'Congeal stopped')), 'execution error')
    return decode_output(generated, text, tokens)


def decode_output(generated, text, tokens):
    marker = 'user\n' + PROMPTS[tokens] + '\nassistant\n'
    prompt = PROMPT_LENGTH[tokens]
    count = GENERATED[tokens]
    check(generated.startswith(marker) and generated.count(marker) == 1 and f'n_predict = {tokens},' in text
          and re.search(rf'samplers time\s*=.*?/\s*{prompt+count} tokens', text)
          and re.search(rf'prompt eval time\s*=.*?/\s*{prompt} tokens', text), 'unexpected chat format')
    output, sep, extra = generated[len(marker):].partition('\n\n')
    check(not extra.strip(), 'unexpected text after answer')
    done = count < tokens
    suffix = ' [end of text]'
    check(text.count('found an EOG token') == int(done) and output.endswith(suffix) == done,
          'unexpected stop reason')
    if tokens >= 128:
        context = CONTEXT[tokens]
        check(re.findall(r'generate: n_ctx = (\d+),', text) == [str(context)]
              and set(re.findall(r'llama_kv_cache: size = .*?\(\s*(\d+) cells', text)) == {str(context)},
              'unexpected context or KV capacity')
    speed = re.search(rf'common_perf_print:\s+eval time\s*=[^\n]*/\s*{count-1} runs\s*'
                      r'\(.*?,\s*([0-9.]+) tokens per second\)', text)
    check(output and sep and speed and float(speed[1]) > 0, 'incomplete decode')
    return output.removesuffix(suffix), float(speed[1])


def verify_matrix(p, log, tokens, timing_only, version, bf16=False, flash=False):
    text = log.read_text(encoding='utf8')
    kernels = {'q4_K', 'q6_K'}
    if not flash:
        kernels.add('bf16' if bf16 else 'f16')
    check('MTLGPUFamilyApple7' in text and re.search(r'simdgroup matrix mul\.\s*=\s*true', text)
          and set(re.findall(r'loaded kernel_mul_mm_(\w+?)_f32_bci=', text)) == kernels,
          'missing SIMD-group matrix kernels')
    if timing_only:
        return
    rows = p.get('dispatchDigests', [])
    order = [r['submission'] for r in rows]
    expected_rows = (4 if flash else 5)*GENERATED[tokens]
    check(len(rows) == expected_rows and not p.get('dispatchDigestsTruncated')
          and order == sorted(set(order)) and 0 < order[0] <= order[-1] <= p['submissions']
          and all(r['gridRuns'] and not r['unknownFunctions'] and not r['indirectGridDispatches']
                  and sum(g[0] for g in r['gridRuns']) == r['count'] for r in rows)
          and sum(r['count'] for r in rows) == p['dispatches']
          and sum(r['directInvocations'] for r in rows) == p['directInvocations'],
          'incomplete SIMD-group matrix trace')
    check_trace(rows, tokens, version, bf16, flash)
    if version != '2.3' or any('sourceFunctionSha256' in row for row in rows):
        check(p.get('transferDigests') == [] and p.get('transferDigestsTruncated') is False,
              'unexpected transfers in matrix run')
        return verify_schedule(rows, tokens, bf16, flash)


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
    flash = opts.flash_attention
    if flash:
        pipelines = 15
        invocations = FLASH_INVOCATIONS[tokens]
        dispatches, submissions = 592*GENERATED[tokens], 5*GENERATED[tokens]
    else:
        pipelines = 16 if opts.simd_matrix else 13
        invocations = INVOCATIONS[tokens][int(opts.simd_matrix)]
        dispatches, submissions = 648*tokens, 6*tokens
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
                                 opts.msl_default or '2.3', opts.bf16_kv, flash)
    else:
        check(p['simd32Accepted'] == p['simd32Queries'] > 0, 'missing SIMD32 support')
    arm, speed = answer(opts.out/'simd.log', p['device'], True, tokens, opts.bf16_kv, flash)
    native, control = answer(opts.out/'native.log', p['device'], False, tokens, opts.bf16_kv, flash)
    check(digest(opts.windows) == reference.WIN_ARCHIVE, 'wrong native control')
    check(arm == native and hashlib.sha256(arm.encode()).hexdigest() == ANSWERS[tokens],
          'greedy generation differs from native Vulkan or the reference')
    check(p['dispatches'] == dispatches and p['submissions'] == submissions and p['directInvocations'] == invocations
          and p['mslRequests'] == 39 and p['computePipelines'] == pipelines and
          p['gpuTimedBatches'] == p['backendBatches'] == p['submissions'] and
          p['mslVersions'] == {opts.msl_default or '2.3': 39} and p['peakDeviceLocalSharedBytes'] > 3 << 30,
          'incomplete Qwen 7B dispatches, shaders or GPU storage')
    extra = (dict(msl=opts.msl_default, manifestSha256=opts.manifest_sha256.lower(),
                  manifestHits=p['manifestHits'], emptyTensorLibraries=2) if opts.msl_default else {})
    if opts.bf16_kv or flash:
        extra.update(kvCache='bf16' if opts.bf16_kv else 'f16', weights='Q4_K_M')
    if flash:
        extra.update(flashAttention=True)
    if tokens >= 128:
        extra.update(tokenLimit=tokens, context=CONTEXT[tokens], language='zh',
                     stopReason='eog' if GENERATED[tokens] < tokens else 'limit')
    if schedule is not None:
        extra.update(scheduleSha256=schedule, tracedSubmissions=len(p['dispatchDigests']))
    return dict(schema=1, device=p['device'], simdMatrix=opts.simd_matrix, tokens=GENERATED[tokens], **extra,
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
    parser.add_argument('--tokens', type=int, choices=tuple(PROMPTS), default=16,
                        help='token cap, 128 and 320 select Chinese with MSL 3.1 Flash Attention')
    parser.add_argument('--timing-only', action='store_true',
                        help='disable matrix tracing for timing while still checking kernels, totals and both answers')
    parser.add_argument('--simd-matrix', action='store_true',
                        help='select the experimental Apple 7 profile and verify the matrix kernel trace')
    parser.add_argument('--flash-attention', action='store_true',
                        help='verify fused prompt and decode attention on Metal 3.1 and native Vulkan')
    parser.add_argument('--bf16-kv', action='store_true', help='use a BF16 KV cache on both devices (MSL 3.1 matrix)')
    parser.add_argument('--msl-default', choices=('3.0', '3.1'), help='requires a pinned Xcode manifest')
    parser.add_argument('--metal-manifest', type=Path)
    parser.add_argument('--manifest-sha256')
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    check(opts.tokens < 128 or opts.flash_attention, 'Chinese checks require --flash-attention')
    check(not opts.flash_attention or (opts.simd_matrix and opts.msl_default == '3.1'),
          'Flash Attention requires an MSL 3.1 manifest and --simd-matrix')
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
               *params(opts.tokens, opts.bf16_kv, opts.flash_attention)]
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
