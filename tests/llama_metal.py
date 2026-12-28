"""Run or verify the b13743 ARM64 llama-completion CPU and Metal controls.

Outputs stay in a new local directory. Supply the published archive and the
model separately. The run extracts only the CLI and its nine linked libraries.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
from llama_release import ROOT, SMALL, QWEN15, check, digest, options, prepare  # noqa: E402

OUTPUT = '414980ecaae54b16f6494706863db761dd03a86828be70272bcb968ac4b75b88'
MODES = ('cpu', 'private', 'shared')
PROMPT = 'Once upon a time'
# CPU greedy text (including the prompt), SIMD32 pipeline count,
# launched invocations, and ordered per-submission function digest.
QUANTIZED = {
    'stories15M-q4_0.gguf': (
        '71e62f13f8a8bf01d6789846b88eec0eb1bc83aa8211c5129103d18bc77f72a6',
        15, 155622064, '9c0caf8a2c3f183b58faeaff060d841628b780ad968c8ab077f42123c701c4d5'),
    'stories15M-q8_0.gguf': (
        '33d7300c6fee4b7f0c4ac5cc32ad5b0ac3eb3385cbf4bed3ad5bf57c88f0eb9f',
        14, 222805936, '172080dd381ef4377148cdb78b5913e8b797a9d52e509495897033743110959b'),
}
# Single-turn release prompts. Each trace pins pipelines, dispatches, direct
# invocations, submissions, direct buffers, mirrored subranges, compute
# submissions and the ordered per-submission function digest.
INSTRUCT = {
    QWEN15: dict(
        prompt='The capital of France is', inputs=13, predictions=2, mirror_bytes=2408448,
        answer='111de5232e7022c5e1f8f6e633f85f6b8bb8f0a5d148f7e89e993b5a9d9ab7cc',
        shared=(7, 678, 2370048, 562, 115, 56, 450,
                '85afb9a072486c9dda12606af6a13e9ba9c84b231f429471b7b8d8aa9f548f9d'),
        simd=(13, 1296, 189994752, 12, 6, 0, 10,
              '34bcfc09d885b619c83bfba34974abc1764630f33ca5e7dbc6b34240ca7e93d7')),
    'SmolLM2-135M-Instruct-Q4_K_M.gguf': dict(
        prompt='The capital of France is', inputs=14, predictions=8,
        answer='e84cd42073eb58da2e3cb99f74ddc05f6880f6c8c6e33c7aa20d31ae25af6280',
        shared=(7, 1944, 1241680, 1448, 63, 0, 1448,
                'a87bc1b2d949a3ac7abc2c3f212fee28f1e72d013117f5ea1500c015b2fae37b'),
        simd=(15, 4832, 94508288, 48, 11, 0, 40,
              '628dd8ba2d66b0598054c347aecefca425f8a2f86b49abd9673a1561247c06a4')),
    'qwen2.5-0.5b-instruct-q4_k_m.gguf': dict(
        prompt='Count from one to twenty in words, separated by commas.', inputs=20, predictions=16,
        mirror_bytes=3010560,
        answer='535180de106f86fdae7b6e77564dd7f2da6054e4cc17ec9ce025e70f3bec0cc6',
        shared=(7, 4656, 2861088, 3856, 99, 384, 3088,
                '1ba54adb442c06b4f06f587fbf58ad0d459196c5e8d67574c1f988b840b0be83'),
        simd=(15, 8896, 327503136, 80, 20, 0, 64,
              '0d4cdc156fd7f6d1f830325145cc95d999dca1c7a0179a49d0c731bdd5fac768')),
}
COUNTING = dict(
    prompt=INSTRUCT['qwen2.5-0.5b-instruct-q4_k_m.gguf']['prompt'], inputs=20, predictions=16,
    answer='f199eadb0995336a1e1248806a8fa38655a681983d44a841d558511bb4b21bbf',
    shared_answer='19de61f5f43355e6d6339cde9bf51177d86c46cb7cd2379b0155f0c2a9ee3721',
    mirror_bytes=6021120,
    shared=(7, 5424, 6165504, 4496, 115, 448, 3600,
            'b3753c78b855a31c4a56a2f8e792ddf82a0a376903fb42b470be87d6dd60b4da'),
    simd=(13, 10368, 505488000, 96, 20, 0, 80,
          '2fc56d3eeab09955837af62b924723b1ea15a49d6ab2be8cebb472903d0056e3'))
SHARED_FUNCTIONS = 'b9462a251e8b237208d36e18a05b1a15d08cdfa9f3ed40841d877d2d5e35e55b'


def launch(opts, mode):
    chat = COUNTING if getattr(opts, 'counting', False) else INSTRUCT.get(opts.model.name)
    command = [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'), *options(opts, mode)]
    command.extend(['-p', chat['prompt'] if chat else PROMPT,
                    '-n', '16' if chat else '64', '-ngl', '0' if mode == 'cpu' else '99', '-t', '1', '--temp', '0',
                    '--seed', '42', '--no-warmup'])
    if opts.model.name in QUANTIZED or chat:
        command.extend(['-fa', 'off'])
    if chat:
        command.extend(['-c', '128', '--single-turn'])
    with (opts.out/(mode+'.log')).open('xb') as log:
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=700)
    check(result.returncode == 0, f'{mode} run failed, see local log')


def completion(log, expected=OUTPUT, chat=None, *, mode=None):
    text = log.read_text(encoding='utf-8')
    check('Validation Error' not in text and 'VUID-' not in text and 'Congeal stopped' not in text,
          'validation or launcher error')
    if chat:
        marker = '\nuser\n' + chat['prompt'] + '\nassistant\n'
        check(text.count(marker) == 1 and 'n_predict = 16,' in text, 'unexpected chat prompt')
        prompt, count = chat['inputs'], chat['predictions']
        check(re.search(rf'prompt eval time\s*=.*?/\s*{prompt} tokens', text) and
              re.search(rf'samplers time\s*=.*?/\s*{prompt+count} tokens', text), 'wrong chat length')
        speed = re.search(rf'\sI common_perf_print:\s+eval time\s*=[^\n]*/\s*{count-1} runs\s*'
                          r'\(.*?,\s*([0-9.]+) tokens per second\)', text)
        body, sep, tail = text.split('\nuser\n', 1)[1].partition('\n\n')
        check(speed and float(speed[1]) > 0 and sep and 'common_perf_print:' in tail,
              'incomplete chat generation')
        data = body.encode('utf-8')
        target = chat.get('shared_answer', chat['answer']) if mode == 'shared' else chat['answer']
        check(hashlib.sha256(data).hexdigest() == target, 'chat answer differs from the pinned transcript')
        return data, float(speed[1])
    check(text.count('\n '+PROMPT) == 1 and 'n_predict = 64,' in text, 'missing or ambiguous prompt')
    check(re.search(r'prompt eval time\s*=.*?/\s*5 tokens', text) and
          re.search(r'samplers time\s*=.*?/\s*69 tokens', text), 'missing token counts')
    match = re.search(r'\sI common_perf_print:\s+eval time\s*=[^\n]*/\s*63 runs\s*'
                      r'\(.*?,\s*([0-9.]+) tokens per second\)', text)
    check(match and float(match[1]) > 0, 'missing decode metrics')
    # Keep generated whitespace. The CLI prints one leading space before
    # the prompt and two newline delimiters before its timing summary.
    output, sep, rest = text.split('\n '+PROMPT, 1)[1].partition('\n\n')
    check(sep and 'common_perf_print:' in rest.splitlines()[0], 'partial completion')
    data = (PROMPT + output).encode('utf-8')
    check(hashlib.sha256(data).hexdigest() == expected, 'output differs from greedy CPU reference')
    return data, float(match[1])


def process(report, hashes, backend, engine, mode, model=SMALL, *, trace_spec=None, initializers=21, counting=False):
    quant = QUANTIZED.get(model)
    chat = COUNTING if counting else INSTRUCT.get(model)
    check(mode in (('cpu', 'shared', 'simd') if quant or chat else MODES) and (quant or chat or model == SMALL),
          'unsupported control')
    expected_family = 'Metal3Compute' if mode == 'simd' else None
    check(report.get('experimentalFamily') == expected_family and report['guestMacOS'] == '14.0',
          'incorrect guest profile')
    check(report['backend'] == 'Vulkan' and report['guestNetwork'] is False
          and report['backendSha256'] == backend and report['engineSha256'] == engine,
          'unexpected backend or engine')
    check(report['status'] == 'guest-exited' and report['exitCode'] == 0 and 'stop' not in report
          and len(report['processes']) == 1, 'incomplete run')
    p = report['processes'][0]
    check(p['architecture'] == 'arm64' and p['arm64Sha256'] == hashes[0]
          and p['linkedSha256'] == hashes[1:] and p['nativeImports'] and p['enteredMain']
          and p['initialized'] == p['initializers'] + p['libraryInitializers'] == initializers
          and p['exitCode'] == p['deniedNetworkCalls'] == 0, 'unexpected guest image or exit')
    check(p['acceptedLibraries'] == p['mslRequests'] == 39 and p['mslVersions'] == {'2.3': 39}
          and p['versionFallbacks'] == p['pipelineFailures'] == 0, 'shader failure or substitution')
    rows = p['dispatchDigests']
    check(not p['dispatchDigestsTruncated'] and not p['draws'] and not p['presents'], 'incomplete compute run')
    if mode == 'simd':
        check(p.get('simd32Queries', 0) > 0 and p['simd32Queries'] == p['simd32Accepted'],
              'the guest did not select SIMD32 compute')
    else:
        check('simd32Queries' not in p and 'simd32Accepted' not in p, 'unexpected profile counters')
    if mode == 'cpu':
        check(not rows and p['submissions'] == p['dispatches'] == p['backendBatches'] ==
              p['computePipelines'] == p['gpuNanoseconds'] == 0, 'unexpected GPU work in CPU control')
        return p
    pipelines, dispatches, invocations, batches = 7, 2752, 84864, 1984
    if trace_spec is not None:
        pipelines, dispatches, invocations, submits, buffers, mirrored, batches, functions = trace_spec
        check(p['mirroredBuffers'] == mirrored and p['mirroredUploadBytes'] == p['mirroredDownloadBytes'],
              'unexpected mirrored transfers')
    elif quant or chat:
        if chat:
            pipelines, dispatches, invocations, submits, buffers, mirrored, batches, functions = chat[mode]
            check(p['mirroredBuffers'] == mirrored and p['mirroredUploadBytes'] == p['mirroredDownloadBytes']
                  and p['mirroredUploadBytes'] == (chat['mirror_bytes'] if mirrored else 0),
                  'unexpected mirrored transfers')
        elif mode == 'simd':
            pipelines, invocations, functions = quant[1:]
            dispatches, batches, submits, buffers = 7936, 64, 128, 67
        else:
            dispatches, invocations, batches = 3264, 816656, 2368
            functions, submits, buffers = SHARED_FUNCTIONS, 2368, 15
    if trace_spec is not None or quant or chat:
        trace = ''.join(r['functionSha256'] for r in rows)
        check(p['submissions'] == submits and p['noCopyBuffers'] == buffers
              and hashlib.sha256(trace.encode('ascii')).hexdigest() == functions,
              'unexpected quantized transfers or kernel sequence')
    check(p['gpuNanoseconds'] > 0 and p['submissions'] == p['backendBatches'] == p['gpuTimedBatches']
          and p['computePipelines'] == pipelines and p['dispatches'] == dispatches
          and p['directInvocations'] == invocations,
          'missing or unexpected Metal dispatches')
    order = [row['submission'] for row in rows]
    check(order and order == sorted(set(order)) and 0 < order[0] <= order[-1] <= p['submissions']
          and len(rows) == batches and all(row['gridRuns'] and row['unknownFunctions'] == 0
                                           and row['functionSha256'] and not row['indirectGridDispatches']
                                           and sum(g[0] for g in row['gridRuns']) == row['count'] for row in rows)
          and sum(row['count'] for row in rows) == p['dispatches']
          and sum(row['directInvocations'] for row in rows) == p['directInvocations'],
          'invalid per-submission launch records')
    return p


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for field in ('archive', 'model', 'engine', 'backend', 'out'):
        ap.add_argument('--'+field, type=Path, required=True)
    ap.add_argument('--gpu', default='4060')
    ap.add_argument('--verify-only', action='store_true')
    ap.add_argument('--counting', action='store_true',
                    help='reproduce the Qwen 1.5B case difference with a longer prompt')
    ap.add_argument('--rotate', type=int, choices=(0, 1, 2), default=0,
                    help='rotate launch order to reduce warm-cache bias across repetitions')
    opts = ap.parse_args()
    check(not opts.counting or opts.model.name == QWEN15, '--counting needs the pinned Qwen 1.5B file')
    if not opts.verify_only:
        check(not opts.out.exists(), 'use a fresh output directory')
    hashes = prepare(opts.archive, opts.model, opts.out/'bin', opts.verify_only)
    backend, engine = digest(opts.backend), digest(opts.engine/'unicorn.dll')
    runs, outputs, identities = {}, {}, set()
    quant = QUANTIZED.get(opts.model.name)
    chat = COUNTING if opts.counting else INSTRUCT.get(opts.model.name)
    modes = ('cpu', 'shared', 'simd') if quant or chat else MODES
    for mode in modes[opts.rotate:] + modes[:opts.rotate]:
        if not opts.verify_only:
            launch(opts, mode)
        report = json.loads((opts.out/(mode+'.json')).read_bytes())
        p = runs[mode] = process(report, hashes, backend, engine, mode, opts.model.name, counting=opts.counting)
        check(opts.gpu.casefold() in p['device'].casefold(), 'unexpected GPU')
        data, speed = completion(opts.out/(mode+'.log'), quant[0] if quant else OUTPUT, chat, mode=mode)
        outputs[mode] = data
        identities.add((p['device'], report['nativeImportsSha256'], report['guestMacOS']))
        print(f"{mode:7} {speed:6.2f} tokens/s, {p['submissions']} submissions, "
              f"{p['dispatches']} dispatches, {p['gpuNanoseconds']/1e6:.3f} ms GPU")
    check(len(identities) == 1, 'control identity mismatch')
    if opts.counting:
        check(outputs['cpu'] == outputs['simd'] != outputs['shared']
              and outputs['cpu'].lower() == outputs['shared'].lower(), 'counting transcript drift')
        print('Reproduced Qwen 1.5B counting difference. SIMD32 matches CPU. Shared capitalizes each number.')
        return
    check(len(set(outputs.values())) == 1, 'control mismatch')
    if quant or chat:
        check(runs['shared']['submissions'] > runs['simd']['submissions']
              and runs['shared']['dispatches'] < runs['simd']['dispatches'],
              'expected increased GPU work and fewer submissions')
        print('PASS release files,', opts.model.name, 'CPU and Metal outputs,',
              chat['predictions'] if chat else 64, 'tokens, two kernel traces')
        return
    a, b = runs['private'], runs['shared']
    check(a['submissions'] > b['submissions'] and a['noCopyBuffers'] > b['noCopyBuffers'],
          'expected fewer transfers with shared buffers')
    # Submission indices shift when transfer-only batches go away. The
    # layouts also change some inline offsets. Compare the kernel sequence,
    # specialization constants, resources by slot and dispatch geometry.
    keys = ('functionSha256', 'constantSha256', 'bindingSha256', 'gridRuns',
            'threadsSha256', 'gridSha256', 'groupSha256', 'extentSha256')
    check(all(x[k] == y[k] for x, y in zip(a['dispatchDigests'], b['dispatchDigests'], strict=True)
              for k in keys), 'Metal launch sequences differ')
    print('PASS release files, model, CPU and Metal outputs, 64 generated tokens, two Metal traces')


if __name__ == '__main__':
    main()
