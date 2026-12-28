"""Check the unmodified b13743 llama-cli and embedded server inside one guest."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llama_metal import ROOT, INSTRUCT, check, digest, options, prepare, process  # noqa: E402

CLI = 'llama-cli'
SMOL = 'SmolLM2-135M-Instruct-Q4_K_M.gguf'
QWEN = 'qwen2.5-0.5b-instruct-q4_k_m.gguf'
INPUT = b'The capital of France is\nThe capital of Italy is\n/exit\n'
TIMING = re.compile(r'\[ Prompt: ([0-9.]+) t/s \| Generation: ([0-9.]+) t/s \]')
# The same trace tuple layout as llama_metal.py. Includes server startup.
WORKLOADS = {
    SMOL: dict(
        shared=(7, 4374, 4011056, 3258, 63, 0, 3258,
                'c76a8a345a0b8002809866cb9c836fbff2024d07ab07fb679986c38e10cdc528'),
        simd=(16, 10872, 282442016, 108, 21, 0, 90,
              '8c71f2fbade1d15e667d4044ea84fcd14a9a4a922e308617789c1e862223915f')),
    QWEN: dict(
        shared=(7, 4947, 4672128, 4121, 99, 420, 3281,
                'ce7aa96cbe8555d55960dbc9e3d846f5a3fa2c8988a6dba3829a828c152d99a4'),
        simd=(18, 9452, 445823872, 85, 21, 0, 68,
              '6eb4457d0d4bc04377bfed215ce86b1ee46adc4620400364ce25d5a768180ae6')),
}


def launch(opts, mode):
    args = options(opts, mode, CLI)
    args[1:1] = ['--guest-loopback']
    args.extend(['-ngl', '0' if mode == 'cpu' else '99', '--simple-io', '-t', '1', '--temp', '0',
                 '--seed', '42', '-c', '256', '-fa', 'off', '-n', '16'])
    if opts.model.name == SMOL:
        args[1:1] = ['--stdin-file', str(opts.out/'input.txt')]
    else:
        args.extend(['--single-turn', '--no-warmup', '-p', INSTRUCT[QWEN]['prompt']])
    command = [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'), *args]
    with (opts.out/(mode+'.log')).open('xb') as log:
        result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, timeout=700)
    check(result.returncode == 0, f'{mode} run failed, see local log')


def verify_text(log, model):
    check('Validation Error' not in log and 'VUID-' not in log and 'Congeal stopped' not in log
          and 'build      : b13743-7635c1fd4' in log and 'model      : /Inputs/'+model+'\n' in log
          and log.count('\nExiting...\n') == 1, 'unexpected CLI, model or exit')
    body = log.split('\n> ', 1)[1].split('\nExiting...\n')[0]
    rates = TIMING.findall(body)
    answers = TIMING.split(body)
    if model == SMOL:
        check(len(rates) == 2 and answers[0] == 'The capital of France is Paris.\n\n'
              and answers[3] == '\n\n> The capital of Italy is Rome.\n\n'
              and answers[6].strip() == '>', 'unexpected console exchange')
    else:
        prompt = INSTRUCT[QWEN]['prompt']+'\n'
        check(len(rates) == 1 and answers[0].startswith(prompt) and answers[0].endswith('\n\n')
              and not answers[3].strip(), 'unexpected single-turn output')
        text = answers[0][len(prompt):-2]
        check(hashlib.sha256(text.encode('utf-8')).hexdigest() ==
              '6996d9cea9d10698e577e80b05f57cfe2a14b355a9f3ca96540f351da2f276bf',
              'answer differs from the CPU control')
    check(all(float(x) > 0 and float(y) > 0 for x, y in rates), 'missing CLI timing')
    return [float(y) for _, y in rates]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('archive', 'model', 'engine', 'backend', 'out'):
        parser.add_argument('--'+field, type=Path, required=True)
    parser.add_argument('--gpu', default='4060')
    parser.add_argument('--verify-only', action='store_true')
    opts = parser.parse_args()
    model = opts.model.name
    check(model in WORKLOADS, 'expected the pinned SmolLM2 or Qwen instruction model')
    if not opts.verify_only:
        check(not opts.out.exists(), 'use a fresh output directory')
    hashes = prepare(opts.archive, opts.model, opts.out/'bin', opts.verify_only, CLI)
    backend, engine = digest(opts.backend), digest(opts.engine/'unicorn.dll')
    if model == SMOL:
        source = opts.out/'input.txt'
        if not opts.verify_only:
            with source.open('xb') as stream:
                stream.write(INPUT)
        check(source.read_bytes() == INPUT, 'different conversation input')
    identities, runs = set(), {}
    for mode in ('cpu', 'shared', 'simd'):
        if not opts.verify_only:
            launch(opts, mode)
        report = json.loads((opts.out/(mode+'.json')).read_bytes())
        p = process(report, hashes, backend, engine, mode, model,
                    trace_spec=WORKLOADS[model].get(mode), initializers=44)
        stats = p['guestLoopback']
        check(opts.gpu.casefold() in p['device'].casefold() and p['errorBytes'] == 0
              and stats['connected'] == stats['accepted'] >= 3 and stats['bytes'] > 0
              and stats['sockets'] == stats['denied'] == 0, 'unexpected device, IPC or open descriptors')
        identities.add((p['device'], report['nativeImportsSha256']))
        rates = verify_text((opts.out/(mode+'.log')).read_text(encoding='utf-8'), model)
        runs[mode] = dict(turns=len(rates), generationTokensPerSecond=rates,
                          submissions=p['submissions'], dispatches=p['dispatches'], **stats)
    check(len(identities) == 1, 'controls use different devices or native imports')
    print(json.dumps(dict(model=model, runs=runs), indent=2, allow_nan=False))


if __name__ == '__main__':
    main()
