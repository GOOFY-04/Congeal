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
import tarfile

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = 'fb427cec41ab9f33b0be11c321cf532b4e469b486a2db37fcaff3ae5c09f313d'
MODEL = '270cba1bd5109f42d03350f60406024560464db173c0e387d91f0426d3bd256d'
OUTPUT = '414980ecaae54b16f6494706863db761dd03a86828be70272bcb968ac4b75b88'
CLI = 'llama-completion'
LIBS = [f'lib{x}.dylib' for x in ('llama-completion-impl', 'llama-common.1', 'llama.1', 'ggml.1',
                                'ggml-cpu.1', 'ggml-blas.1', 'ggml-metal.1', 'ggml-rpc.1', 'ggml-base.1')]
MODES = ('cpu', 'private', 'shared')
PROMPT = 'Once upon a time'


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def prepare(archive, model, folder, verify):
    check(digest(archive) == ARCHIVE, 'expected b13743 macOS arm64 archive')
    check(model.name == 'stories260K.gguf' and digest(model) == MODEL, 'expected stories260K.gguf')
    if not verify:
        folder.mkdir(parents=True, exist_ok=False)
    result = []
    with tarfile.open(archive, 'r:gz') as tar:
        for name in [CLI, *LIBS]:
            # The hashed upstream release contains versioned symlinks. Read
            # their in-archive targets and materialize regular files on Windows.
            with tar.extractfile('llama-b13743/' + name) as src:
                data = src.read()
            if not verify:
                with (folder/name).open('xb') as dst:
                    dst.write(data)
            sha = hashlib.sha256(data).hexdigest()
            check(sha == digest(folder/name), 'guest file differs from release')
            result.append(sha)
    return [*result, digest(ROOT/'pebble-lab/build/libc++.1.dylib')]


def launch(opts, mode):
    directory = opts.out/'bin'
    command = [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'), 'run', '--gpu', opts.gpu,
               '--engine', str(opts.engine), '--backend', str(opts.backend), '--native-imports',
               '--guest-macos', '14.0', '--timeout', '600', '--high-qos', '--prefer-performance-cores',
               '--report', str(opts.out/(mode+'.json')), '--input', str(opts.model),
               '--digest-transfers', '--grid-runs']
    for lib in LIBS:
        command.extend(['--library', str(directory/lib)])
    if mode == 'shared':
        command.extend(['--guest-env', 'GGML_METAL_SHARED_BUFFERS_ENABLE=1'])
    command.extend([str(directory/CLI), '--', '-m', '/Inputs/stories260K.gguf', '-p', PROMPT,
                    '-n', '64', '-ngl', '0' if mode == 'cpu' else '99', '-t', '1', '--temp', '0',
                    '--seed', '42', '--no-warmup'])
    with (opts.out/(mode+'.log')).open('xb') as log:
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=700)
    check(result.returncode == 0, f'{mode} run failed, see local log')


def completion(log):
    text = log.read_text(encoding='utf-8')
    check('Validation Error' not in text and 'VUID-' not in text and 'Congeal stopped' not in text,
          'validation or launcher error')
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
    check(hashlib.sha256(data).hexdigest() == OUTPUT, 'output differs from greedy CPU reference')
    return data, float(match[1])


def process(report, hashes, backend, engine, mode):
    check(report['backend'] == 'Vulkan' and report['guestNetwork'] is False
          and report['backendSha256'] == backend and report['engineSha256'] == engine,
          'unexpected backend or engine')
    check(report['status'] == 'guest-exited' and report['exitCode'] == 0 and 'stop' not in report
          and len(report['processes']) == 1, 'incomplete run')
    p = report['processes'][0]
    check(p['architecture'] == 'arm64' and p['arm64Sha256'] == hashes[0]
          and p['linkedSha256'] == hashes[1:] and p['nativeImports'] and p['enteredMain']
          and p['initialized'] == p['initializers'] + p['libraryInitializers'] == 21
          and p['exitCode'] == p['deniedNetworkCalls'] == 0, 'unexpected guest image or exit')
    check(p['acceptedLibraries'] == p['mslRequests'] == 39 and p['mslVersions'] == {'2.3': 39}
          and p['versionFallbacks'] == p['pipelineFailures'] == 0, 'shader failure or substitution')
    rows = p['dispatchDigests']
    check(not p['dispatchDigestsTruncated'] and not p['draws'] and not p['presents'], 'incomplete compute run')
    if mode == 'cpu':
        check(not rows and p['submissions'] == p['dispatches'] == p['backendBatches'] ==
              p['computePipelines'] == p['gpuNanoseconds'] == 0, 'unexpected GPU work in CPU control')
        return p
    check(p['gpuNanoseconds'] > 0 and p['submissions'] == p['backendBatches'] == p['gpuTimedBatches']
          and p['computePipelines'] == 7 and p['dispatches'] == 2752 and p['directInvocations'] == 84864,
          'missing or unexpected Metal dispatches')
    order = [row['submission'] for row in rows]
    check(order and order == sorted(set(order)) and 0 < order[0] <= order[-1] <= p['submissions']
          and len(rows) == 1984 and all(row['gridRuns'] and row['unknownFunctions'] == 0
                                        and row['functionSha256'] for row in rows)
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
    opts = ap.parse_args()
    if not opts.verify_only:
        check(not opts.out.exists(), 'use a fresh output directory')
    hashes = prepare(opts.archive, opts.model, opts.out/'bin', opts.verify_only)
    backend, engine = digest(opts.backend), digest(opts.engine/'unicorn.dll')
    runs, outputs, identities = {}, set(), set()
    for mode in MODES:
        if not opts.verify_only:
            launch(opts, mode)
        report = json.loads((opts.out/(mode+'.json')).read_bytes())
        p = runs[mode] = process(report, hashes, backend, engine, mode)
        data, speed = completion(opts.out/(mode+'.log'))
        outputs.add(data)
        identities.add((p['device'], report['nativeImportsSha256'], report['guestMacOS']))
        print(f"{mode:7} {speed:6.2f} tokens/s, {p['submissions']} submissions, "
              f"{p['dispatches']} dispatches, {p['gpuNanoseconds']/1e6:.3f} ms GPU")
    check(len(identities) == len(outputs) == 1, 'control mismatch')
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
