"""Run the ARM64 b13743 llama-bench controls and validate their JSONL and GPU traces."""
import argparse
import json
import math
from pathlib import Path
import statistics
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llama_metal import ROOT, QWEN15, check, digest, options, prepare, process  # noqa: E402

CLI = 'llama-bench'
MODES = ('cpu', 'shared', 'simd')
PROMPT, GENERATION, REPETITIONS = 32, 16, 3
# The guest warms each workload up before measuring it. Pin the full command
# stream (including warmup) using the same tuple layout as llama_metal.py.
WORKLOADS = {
    QWEN15: dict(
        params=1777088000, size=1111370240,
        shared=(7, 17967, 30637056, 14893, 225, 1376, 11925,
                '21ce2ffe64fb585d97a23e3b4d3b500be173c506014f595f9632b629a880fd91'),
        simd=(13, 34344, 2478990720, 318, 59, 0, 265,
              'fb4f643916173d95b46a919f7fa7adaf071692c470888638afd63e9f2074f461')),
    'stories15M-q4_0.gguf': dict(
        params=24407712, size=18350208,
        shared=(7, 2703, 1815176, 1961, 17, 0, 1961,
                '703cda780821c4904d397a32c3851640d438d32a3c3353023ced7f3c7ddb2db9'),
        simd=(13, 6572, 171056832, 106, 58, 0, 53,
              'b9fc32ad881c6ff45ece1ebc22a32b3beff539da43403d74f33ca8dd6903aba1')),
    'qwen2.5-0.5b-instruct-q4_k_m.gguf': dict(
        params=630167424, size=485452288,
        shared=(7, 15423, 14275296, 12869, 237, 1184, 10229,
                'e4a0dbd092670db475fac06511fe73e17adf79063eee199309fc67bce295acc0'),
        simd=(15, 29468, 1381892320, 265, 59, 0, 212,
              '1675d21fc608c9cee3b0d5dc1b3a7ec947b9887fec122716d460e63ff9a8e675')),
}


def launch(opts, mode, *, env=None):
    command = [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'), *options(opts, mode, CLI),
               '-ngl', '0' if mode == 'cpu' else '99', '-p', str(PROMPT), '-n', str(GENERATION),
               '-r', str(REPETITIONS), '-o', 'jsonl', '-t', '1', '-fa', 'off']
    with (opts.out/(mode+'.log')).open('xb') as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=700, env=env)
    check(result.returncode == 0, f'{mode} run failed, see local log')


def throughput(row, tokens):
    ns, ts = row['samples_ns'], row['samples_ts']
    check(len(ns) == len(ts) == REPETITIONS and all(type(n) is int and n > 0 for n in ns),
          'incomplete or invalid samples')
    rates = [tokens*1e9/n for n in ns]
    # Individual rates have six significant digits. The summary has six decimals.
    check(all(math.isclose(t, rate, rel_tol=5e-6) for t, rate in zip(ts, rates))
          and row['avg_ns'] == sum(ns)//REPETITIONS
          and abs(row['avg_ts']-statistics.mean(rates)) <= 5.1e-7
          and abs(row['stddev_ts']-statistics.stdev(rates)) <= 5.1e-7,
          'reported throughput differs from timings')
    return dict(mean=row['avg_ts'], stdev=row['stddev_ts'], samples=ts)


def results(text, mode, device, model, *, windows=None):
    check('Validation Error' not in text and 'VUID-' not in text and 'Congeal stopped' not in text,
          'validation or launcher error')
    rows = [json.loads(s) for s in text.splitlines() if s.startswith('{')]
    spec = WORKLOADS[model]
    expected = dict(build_commit='7635c1fd4', build_number=13743, cpu_info='Accelerate, Translated ARM64',
                    gpu_info=device, backends='MTL,BLAS', model_filename='/Inputs/'+model,
                    model_size=spec['size'], model_n_params=spec['params'], n_batch=2048, n_ubatch=512,
                    repack=model != QWEN15, n_threads=1, n_gpu_layers=0 if mode == 'cpu' else 99, flash_attn=0, n_depth=0,
                    type_k='f16', type_v='f16', type_act='f32', no_kv_offload=False, embeddings=False)
    if windows is not None:
        # Native -dev selects one adapter. gpu_info can list all adapters,
        # including an integrated GPU. Check the selected device in both
        # the timing record and the verbose layer-placement log.
        expected.pop('cpu_info')
        expected.pop('gpu_info')
        expected.pop('model_filename')
        expected.update(devices=windows, backends='Vulkan')
        check(all(Path(row['model_filename']).name == model and device in row['gpu_info'].split(', ')
                  for row in rows), 'unexpected native benchmark model or GPU')
    check([(row['n_prompt'], row['n_gen']) for row in rows] == [(PROMPT, 0), (0, GENERATION)]
          and all(row[k] == v for row in rows for k, v in expected.items()), 'unexpected benchmark options')
    return dict(pp32=throughput(rows[0], PROMPT), tg16=throughput(rows[1], GENERATION))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('archive', 'model', 'engine', 'backend', 'out'):
        parser.add_argument('--'+field, type=Path, required=True)
    parser.add_argument('--gpu', default='4060')
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--first', choices=MODES, default='cpu', help='rotate the run order')
    opts = parser.parse_args()
    model = opts.model.name
    check(model in WORKLOADS, 'expected a pinned benchmark GGUF')
    if not opts.verify_only:
        check(not opts.out.exists(), 'use a fresh output directory')
    hashes = prepare(opts.archive, opts.model, opts.out/'bin', opts.verify_only, CLI)
    backend, engine = digest(opts.backend), digest(opts.engine/'unicorn.dll')
    runs, identities = {}, set()
    first = MODES.index(opts.first)
    for mode in MODES[first:]+MODES[:first]:
        if not opts.verify_only:
            launch(opts, mode)
        report = json.loads((opts.out/(mode+'.json')).read_bytes())
        p = process(report, hashes, backend, engine, mode, model,
                    trace_spec=WORKLOADS[model].get(mode), initializers=22)
        check(opts.gpu.casefold() in p['device'].casefold(), 'unexpected GPU')
        identities.add((p['device'], report['nativeImportsSha256']))
        text = (opts.out/(mode+'.log')).read_text(encoding='utf-8')
        runs[mode] = dict(**results(text, mode, p['device'], model), submissions=p['submissions'],
                          dispatches=p['dispatches'], elapsedSeconds=report['elapsedSeconds'])
    check(len(identities) == 1, 'controls use different devices or native imports')
    print(json.dumps(dict(model=model, tokensPerSecond=runs), indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
