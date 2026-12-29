"""Compare existing ARM64 llama-perplexity runs with pinned Windows x64 CPU and Vulkan controls."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import llama_bench as bench  # noqa: E402
import llama_distribution as dist  # noqa: E402
from llama_release import QWEN15, MODEL_SHA, check, digest  # noqa: E402

WIN_ARCHIVE = 'd6c64cfcc83d06215347d721d76b2ed865e4ae248b09117bb2a3a469b7450832'
LAYERS = {'qwen2.5-0.5b-instruct-q4_k_m.gguf': 25, QWEN15: 29}
TOOLS = ('llama-perplexity', 'llama-bench')


def unpack(archive, folder):
    """Materialize only the two tools and their dependencies in a fresh directory."""
    check(digest(archive) == WIN_ARCHIVE, 'expected b13743 Windows x64 Vulkan ZIP')
    files = {'ggml.dll', 'ggml-base.dll', 'ggml-vulkan.dll', 'llama.dll', 'libomp.dll', 'llama-common.dll'}
    files.update(tool + ext for tool in TOOLS for ext in ('.exe', '-impl.dll'))
    with zipfile.ZipFile(archive) as source:
        files.update(n for n in source.namelist() if re.fullmatch(r'ggml-cpu-[a-z0-9]+\.dll', n))
        for name in sorted(files):
            with (folder/name).open('xb') as dest:
                dest.write(source.read(name))


def device_name(guest):
    report = json.loads((guest/'simd.json').read_bytes())
    return report['processes'][0]['device']


def select_adapter(devices, name):
    # Require one exact match. Never guess which of multiple GPUs is discrete.
    entries = re.findall(r'^[ \t]*(Vulkan[0-9]+): (.+?) \([0-9]+ MiB, [0-9]+ MiB free\)\r?$',
                         devices, re.M)
    ids = [key for key, label in entries if label == name]
    check(len(ids) == 1 and sum(key == ids[0] for key, _ in entries) == 1,
          'expected one Vulkan adapter matching the ARM64 run')
    return ids[0]


def command(tool, model, adapter, kld):
    cmd = [str(tool), '-m', str(model), '-ngl', '0' if adapter == 'none' else '99',
           '-t', '1', '-fa', 'off', '-dev', adapter, '-v']
    if tool.stem == 'llama-perplexity':
        cmd += ['-p', dist.TEXT, '-c', str(dist.CONTEXT), '-b', str(dist.CONTEXT),
                '-ub', str(dist.CONTEXT), '--no-warmup', '--chunks', str(dist.CHUNKS),
                '--kl-divergence-base', kld]
        if model.name == QWEN15:
            cmd += ['--no-repack']
    else:
        cmd += ['-p', str(bench.PROMPT), '-n', str(bench.GENERATION), '-r', str(bench.REPETITIONS),
                '-o', 'jsonl', '--repack', str(int(model.name != QWEN15))]
    return cmd


def launch(args, name):
    check(os.name == 'nt', 'the native controls need Windows')
    args.out.mkdir(parents=True, exist_ok=False)
    # Pin the binaries and settings. Leave system Vulkan driver discovery enabled.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('LLAMA_', 'GGML_'))}
    with tempfile.TemporaryDirectory(dir=args.out) as work:
        folder = Path(work).resolve()
        unpack(args.windows, folder)
        inventory = subprocess.run([str(folder/'llama-perplexity.exe'), '--list-devices'],
                                   cwd=folder, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   timeout=60, check=True).stdout
        adapter = select_adapter(inventory.decode('utf-8'), name)
        metadata = dict(archive=WIN_ARCHIVE, model=MODEL_SHA[args.model.name], adapter=adapter, device=name)
        for mode in (('cpu', 'vulkan') if args.first == 'cpu' else ('vulkan', 'cpu')):
            selected = 'none' if mode == 'cpu' else adapter
            path = args.out/(mode+'.kld')
            for tool in TOOLS:
                f = args.out/(mode+'-'+tool+'.log')
                cmd = command(folder/(tool+'.exe'), args.model.resolve(), selected, path.name)
                with f.open('xb') as log:
                    result = subprocess.run(cmd, cwd=args.out, env=env, stdout=log, stderr=subprocess.STDOUT,
                                            timeout=300)
                check(result.returncode == 0, f'{tool} failed on {mode}, see local log')
                metadata[f.name] = digest(f)
            metadata[path.name] = digest(path)
    check(digest(args.model) == metadata['model'], 'model changed during native run')
    with (args.out/'controls.json').open('x', encoding='utf-8') as f:
        json.dump(metadata, f, indent=2)


def placement(log, adapter, device, total):
    cpu = adapter == 'none'
    layers = re.findall(r'offloaded (\d+/\d+) layers to GPU', log)
    check(layers and set(layers) == {f'{0 if cpu else total}/{total}'}, 'unexpected GPU layer count')
    selected = re.findall(r'using device (Vulkan\d+) \((.+?)\) \(', log)
    buffers = re.findall(r'\b(Vulkan\d+) model buffer size =\s+(\d+\.\d+) MiB', log)
    if cpu:
        check(not selected and not buffers, 'unexpected GPU in native CPU run')
    else:
        # llama-perplexity also reports a zero-byte sizing pass. The last
        # load must use the model buffer of this pinned build and quantization.
        mib = {25: '373.71', 29: '934.69'}[total]
        check(set(selected) == {(adapter, device)} and buffers and buffers[-1] == (adapter, mib)
              and all(index == adapter and size in ('0.00', mib) for index, size in buffers),
              'unexpected Vulkan placement or empty model buffer')
    check('VUID-' not in log and 'Validation Error' not in log and 'VK_ERROR_' not in log,
          'native validation or Vulkan error')


def verify(args, name):
    meta = json.loads((args.out/'controls.json').read_bytes())
    model = args.model.name
    check(meta['archive'] == WIN_ARCHIVE == digest(args.windows) and meta['model'] == MODEL_SHA[model]
          and meta['device'] == name and re.fullmatch(r'Vulkan\d+', meta['adapter']),
          'unexpected native inputs')

    def file(path):
        check(digest(path) == meta[path.name], 'native output changed')
        return path.read_bytes()

    distributions, speeds = {}, {}
    for mode in ('cpu', 'vulkan'):
        adapter = 'none' if mode == 'cpu' else meta['adapter']
        logs = [file(args.out/(mode+'-'+tool+'.log')).decode('utf-8') for tool in TOOLS]
        for log in logs:
            placement(log, adapter, name, LAYERS[model])
        text, timing = logs
        estimates = re.findall(r'Final estimate: PPL = ([0-9]+\.[0-9]+) \+/-', text)
        check(len(estimates) == 1 and 'n_threads = 1 (n_threads_batch = 1)' in text
              and 'calculating perplexity over 2 chunks, n_ctx=32, batch_size=32, n_seq=1' in text
              and f'saving all logits to {mode}.kld' in text
              and re.search(r'flash_attn\s+= disabled', text), 'unexpected native perplexity run')
        ppl = float(estimates[0])
        raw = file(args.out/(mode+'.kld'))
        distributions[mode] = ppl, dist.decode(raw, 151936, ppl)
        speeds[mode] = bench.results(timing, mode, name, model, windows=adapter)
    return distributions, speeds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('archive', 'windows', 'model', 'engine', 'backend', 'guest', 'out'):
        parser.add_argument('--'+key, type=Path, required=True)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--first', choices=('cpu', 'vulkan'), default='vulkan')
    parser.add_argument('--verify-only', action='store_true')
    args = parser.parse_args()
    check(args.model.name in LAYERS, 'expected one of the two pinned Qwen models')
    # Revalidate all three original runs without rerunning or changing the CPU regression gate.
    guest = dist.controls(argparse.Namespace(**{**vars(args), 'out': args.guest, 'verify_only': True}))
    name = device_name(args.guest)
    if not args.verify_only:
        launch(args, name)
    native, timings = verify(args, name)
    comparisons = {ref: {mode: dist.compare(data, run) for mode, run in guest.items()}
                   for ref, data in native.items()}
    print(json.dumps(dict(model=args.model.name, device=name,
                          nativePpl={mode: r[0] for mode, r in native.items()},
                          nativeTokensPerSecond=timings, againstNative=comparisons), indent=2, allow_nan=False))
    result = comparisons['vulkan']['simd']
    check(result['top1Matches'] == dist.ROWS and result['meanKL'] < 0.001
          and abs(result['relativePpl']) < 0.005, 'SIMD32 outside short-input Vulkan comparison limits')


if __name__ == '__main__':
    main()
