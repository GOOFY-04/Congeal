"""Compare ARM64 SIMD32 on the same DLL with cached and GPU-local shared allocations."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llama_bench as bench  # noqa: E402
import llama_distribution as dist  # noqa: E402
from llama_metal import check, digest, prepare, process  # noqa: E402

POLICIES = ('cached', 'local')


def measure(args, policy, test):
    folder = args.out/policy/test.CLI
    model = args.model.name
    spec = test.WORKLOADS[model]
    # Previous results have one bin folder per policy and tool.
    binary = args.out/'bin' if (args.out/'bin').exists() else folder/'bin'
    hashes = prepare(args.archive, args.model, binary, True, test.CLI)
    mode = 'simd'
    if not args.verify_only:
        folder.mkdir(parents=True)
        env = dict(os.environ, RM_LOCAL_SHARED=str(int(policy == 'local')))
        test.launch(argparse.Namespace(**{**vars(args), 'out': folder, 'guest_bin': binary}), mode, env=env)
    report = json.loads((folder/'simd.json').read_bytes())
    p = process(report, hashes, digest(args.backend), digest(args.engine/'unicorn.dll'), mode, model,
                trace_spec=spec[mode], initializers=22 if test is bench else 21)
    check(args.gpu.casefold() in p['device'].casefold(), 'unexpected adapter')
    log = (folder/'simd.log').read_text(encoding='utf-8')
    check(not any(word in log for word in ('Validation Error', 'VUID-', 'SYNC-HAZARD', 'VK_ERROR_')),
          'Vulkan error in control')
    size = p.get('peakDeviceLocalSharedBytes')
    restored = p['deviceLocalRestoreBytes']
    if policy == 'cached':
        check(size == restored == 0, 'unexpected device-local allocation')
    else:
        check(isinstance(size, int) and 16 << 20 < size <= p['peakBufferBytes'] and restored == size,
              'expected a complete device-local mapping and restore')
    stats = dict(elapsedSeconds=report['elapsedSeconds'], guestGpuSeconds=p['gpuNanoseconds']/1e9,
                 localSharedPeak=size, restoreBytes=restored, dispatches=p['dispatches'])
    if args.require_batching:
        batched = {key: p.get(key, 0) for key in ('batchedComputeDispatches', 'batchedComputeBindings',
                                                 'batchedComputeBarriers', 'batchedComputeBytesCalls',
                                                 'batchedThreadgroupLengths')}
        check(p['unretainedCommandBuffers'] > 0 and all(v > 0 for v in batched.values())
              and batched['batchedComputeDispatches'] <= p['dispatches']
              and batched['batchedComputeBytesCalls'] + batched['batchedThreadgroupLengths']
              <= batched['batchedComputeBindings'], 'incomplete compute batching')
        stats.update(batched)
    if test is bench:
        stats.update(bench.results(log, mode, p['device'], model))
    else:
        stats['ppl'], _ = dist.read_result(folder, mode, spec['vocab'], p['exportedData'])
        stats['kldSha256'] = p['exportedData']['sha256']
    return (p['device'], report['nativeImportsSha256'], report['backendSha256'], report['engineSha256']), stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ('archive', 'model', 'engine', 'backend', 'out'):
        parser.add_argument('--'+field, required=True, type=Path)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--first', choices=POLICIES, default='cached')
    parser.add_argument('--verify-only', action='store_true')
    parser.add_argument('--require-batching', action='store_true', help='check optional vector engine fast paths')
    args = parser.parse_args()
    check(args.model.name in (bench.QWEN15, 'qwen2.5-0.5b-instruct-q4_k_m.gguf'), 'expected Qwen')
    if not args.verify_only:
        args.out.mkdir(parents=True, exist_ok=False)
        prepare(args.archive, args.model, args.out/'bin', False, dist.CLI, also=(bench.CLI,))
    order = POLICIES if args.first == 'cached' else POLICIES[::-1]
    identities = set()
    results = {policy: {} for policy in order}
    for test in (dist, bench):
        for policy in order:
            key, stats = measure(args, policy, test)
            identities.add(key)
            results[policy][test.CLI] = stats
        check(len(identities) == 1, 'changed adapter or runtime')
        if test is dist:
            check(all(results['cached'][test.CLI][k] == results['local'][test.CLI][k]
                      for k in ('kldSha256', 'ppl')), 'placement changed the distribution')
    print(json.dumps(results, allow_nan=False, indent=2))


if __name__ == '__main__':
    main()
