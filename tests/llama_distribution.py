"""Compare b13743 ARM64 llama-perplexity outputs over a fixed, short input.

Run the unmodified CPU, shared-buffer and SIMD32 paths. The guest's KLD file
contains clipped, quantized log probabilities. Report approximate distances
and the utility's original perplexity without assuming that tokens coincide.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llama_metal import ROOT, check, digest, options, prepare, process  # noqa: E402

CLI = 'llama-perplexity'
FILE = '/tmp/control.kld'
TEXT = (
    'On a clear morning the bridge crew counted each plank before the first train arrived. A '
    'small red flag marked the part of the rail that still needed paint. When the bell rang, two '
    'people closed the gate and the others stepped into the shade. The train came across the '
    'river carrying fruit, paper, and a single brass clock. After the cars had passed, a worker '
    'returned to the platform and wrote down the time. The next train would come at noon. A '
    'child on the far bank waved at the driver and ran home along the narrow path through the '
    'trees. The river was already bright and the water made long lines beneath the bridge. A few '
    'minutes later the morning wind began to stir the leaves.'
)
# Pinned b13743 context, input token sequence and vocabulary. No raw model
# parameters, token arrays, logit dumps or generated answers are distributed.
HEADERS = {
    32000: '152e9ed015f27cec5cdd61f1841d147af4dcb3254148f34302777d8d39ef3a01',
    49152: 'c829f71c2b1fc8d54863f61a593618642d3dc3f8c86bb61d87d5b65277560c91',
    151936: '0b10cf7bcfe23a14237c2f1f73323d9ed5ab9643af51202c69f80f70ce25734d',
}
# Compute pipeline count, dispatches, direct invocations, submissions, direct
# and mirrored buffers, compute submissions, ordered function digest.
STORIES_SHARED = (6, 102, 634880, 74, 15, 0, 74, '2f9beaafb927ae3782bf588c1ba99e88d77784a9b3cb0e2ca2804de3342517e9')
WORKLOADS = {
    'stories15M-q4_0.gguf': dict(
        vocab=32000, shared=STORIES_SHARED,
        simd=(12, 248, 88295424, 4, 5, 0, 2, 'b6ffcd0e9d8048378671ba534cb3bdce30d01ed8b1cd4d2ddff511af9e2f95b7')),
    'stories15M-q8_0.gguf': dict(
        vocab=32000, shared=STORIES_SHARED,
        simd=(11, 248, 149022720, 4, 5, 0, 2, '1f15d1b6ef7851b52f351923f7950aaaa07a4cf41146a805081b053ba75d2cab')),
    'SmolLM2-135M-Instruct-Q4_K_M.gguf': dict(
        vocab=49152,
        shared=(6, 486, 3653632, 362, 63, 0, 362, '1abf05f3d8c7aace0a1979bf0429d07be224093634d0b4260acca9c8fe8b6cb2'),
        simd=(14, 1208, 312131584, 12, 5, 0, 10, 'ab9ecbcd1a3ed5b421ff33d1f465f4ee1b7324ee6a7892c0819aa601bd084d84')),
    'qwen2.5-0.5b-instruct-q4_k_m.gguf': dict(
        vocab=151936,
        shared=(7, 582, 5111808, 530, 167, 4, 386, 'd354564a360daa077c01e4a05d92850293957366a072d6c639dde3e41ff0facf'),
        simd=(15, 1112, 625680384, 10, 6, 0, 8, '5fc614dc641e91a540b375c4a6ae0606f3c7352b662c5d8776d42e3ec61aa3cd')),
}
CONTEXT, CHUNKS = 32, 2
HEADER = 20 + 4*CONTEXT*CHUNKS
ROWS = (CONTEXT//2 - 1)*CHUNKS


class Capture:
    """Copy one fixed virtual output from the exited guest into a new host file."""

    def __init__(self, dest):
        self.dest = dest

    def started(self, vm):
        check(FILE not in vm.extension.files, 'unexpected preexisting output')

    def finished(self, vm, code):
        check(code == 0, 'guest did not exit normally')
        data = vm.extension.files.get(FILE)
        check(data and len(data) <= 16 << 20 and data[:8] == b'_logits_', 'missing guest logits')
        with self.dest.open('xb') as stream:
            stream.write(data)
        print('Saved KLD', hashlib.sha256(data).hexdigest(), flush=True)


def launch(opts, mode):
    args = options(opts, mode, CLI)
    cmd = [sys.executable, '-I', '-B', '-u', str(Path(__file__).resolve()), '_capture',
           str(opts.out/(mode+'.kld')), *args, '-p', TEXT, '-ngl', '0' if mode == 'cpu' else '99',
           '-c', str(CONTEXT), '-b', str(CONTEXT), '-ub', str(CONTEXT), '-t', '1', '-fa', 'off',
           '--no-warmup', '--chunks', str(CHUNKS), '--kl-divergence-base', FILE]
    with (opts.out/(mode+'.log')).open('xb') as log:
        result = subprocess.run(cmd, stdout=log, stderr=subprocess.STDOUT, timeout=700)
    check(result.returncode == 0, f'{mode} run failed, see local log')


def decode(data, vocab, estimate):
    # Format from ggml-org/llama.cpp b13743 tools/perplexity/perplexity.cpp.
    dtype = np.dtype([('scale', '<f4'), ('base', '<f4'), ('bins', '<u2', (vocab + vocab % 2,))])
    check(len(data) == HEADER + ROWS*dtype.itemsize and
          struct.unpack_from('<8sIII', data) == (b'_logits_', CONTEXT, vocab, CHUNKS)
          and hashlib.sha256(data[:HEADER]).hexdigest() == HEADERS[vocab], 'unexpected KLD shape or tokens')
    tokens = np.frombuffer(data, '<i4', CONTEXT*CHUNKS, 20).reshape(CHUNKS, CONTEXT)
    rows = np.frombuffer(data, dtype, ROWS, HEADER)
    scale, base = rows['scale'].astype('f8'), rows['base'].astype('f8')
    check(np.all((scale > 0) & (scale <= 16.001/65535)) and np.all((base < 0) & (base >= -30)),
          'invalid log probability range')
    bins = rows['bins'][:, :vocab]
    check(np.all(bins.max(axis=1) == 65535) and np.all(bins.min(axis=1) == 0), 'missing logit extrema')
    logp = bins*scale[:, None] + base[:, None]
    targets = tokens[:, CONTEXT//2+1:].ravel()
    # These golden inputs never hit the guest's clipping floor for the
    # observed next token. The rounded PPL must agree with the KLD payload.
    observed = (np.arange(ROWS), targets)
    check(np.all(bins[observed] > 0) and abs(np.exp(-logp[observed].mean())/estimate-1) < 0.0002,
          'PPL and target log probabilities differ')
    weights = np.exp(logp)
    sums = weights.sum(axis=1, keepdims=True)
    # Clamping all low logits to max-16 increases total mass by <= V*exp(-16).
    check(np.all((sums >= 0.9998) & (sums <= 1.0002 + vocab*np.exp(-16))), 'bad probability mass')
    return weights/sums


def read_result(folder, mode, vocab):
    path = folder/(mode+'.kld')
    log = (folder/(mode+'.log')).read_text(encoding='utf-8')
    check(path.stat().st_size <= 16 << 20 and re.findall(r'Saved KLD ([a-f0-9]{64})', log) == [digest(path)]
          and f'saving all logits to {FILE}' in log
          and 'calculating perplexity over 2 chunks, n_ctx=32, batch_size=32, n_seq=1' in log,
          'incomplete or changed KLD run')
    values = re.findall(r'Final estimate: PPL = ([0-9]+\.[0-9]+) \+/-', log)
    check(len(values) == 1 and 1 < float(values[0]) < vocab, 'invalid PPL')
    estimate = float(values[0])
    return estimate, decode(path.read_bytes(), vocab, estimate)


def compare(cpu, metal):
    ref, p = cpu
    result, q = metal
    variation = np.abs(p-q).sum(axis=1)*0.5
    kl = (p*np.log(p/q)).sum(axis=1)
    changed = np.flatnonzero(p.argmax(axis=1) != q.argmax(axis=1)).tolist()
    return dict(ppl=result, relativePpl=result/ref-1, top1Matches=ROWS-len(changed), changedRows=changed,
                meanTotalVariation=float(variation.mean()), maxTotalVariation=float(variation.max()),
                meanKL=float(kl.mean()))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for field in ('archive', 'model', 'engine', 'backend', 'out'):
        ap.add_argument('--'+field, type=Path, required=True)
    ap.add_argument('--gpu', default='4060')
    ap.add_argument('--verify-only', action='store_true')
    opts = ap.parse_args()
    check(opts.model.name in WORKLOADS, 'expected a pinned quantized GGUF')
    spec = WORKLOADS[opts.model.name]
    if not opts.verify_only:
        check(not opts.out.exists(), 'use a fresh output directory')
    hashes = prepare(opts.archive, opts.model, opts.out/'bin', opts.verify_only, CLI)
    backend, engine = digest(opts.backend), digest(opts.engine/'unicorn.dll')
    runs, identities = {}, set()
    for mode in ('cpu', 'shared', 'simd'):
        if not opts.verify_only:
            launch(opts, mode)
        report = json.loads((opts.out/(mode+'.json')).read_bytes())
        p = process(report, hashes, backend, engine, mode, opts.model.name, trace_spec=spec.get(mode))
        identities.add((p['device'], report['nativeImportsSha256']))
        check(opts.gpu.casefold() in p['device'].casefold(), 'unexpected GPU')
        runs[mode] = read_result(opts.out, mode, spec['vocab'])
    check(len(identities) == 1, 'controls use different devices or native imports')
    metrics = {mode: compare(runs['cpu'], runs[mode]) for mode in ('shared', 'simd')}
    print(json.dumps(dict(model=opts.model.name, vocabulary=spec['vocab'], positions=ROWS,
                          cpuPpl=runs['cpu'][0], **metrics), indent=2, allow_nan=False))
    # Small deterministic regression cases only. These limits flag drift in
    # the tested implementations and do not certify numerical equivalence.
    for mode, m in metrics.items():
        check(abs(m['relativePpl']) < 0.035 and m['top1Matches'] >= 26
              and m['meanTotalVariation'] < 0.05 and m['meanKL'] < 0.007,
              f'{mode} outside short-input regression limits')


if __name__ == '__main__':
    if sys.argv[1:2] == ['_capture']:
        sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
        from runner import main as run
        raise SystemExit(run(sys.argv[3:], observer=Capture(Path(sys.argv[2]))))
    main()
