"""Run a local ARM64 llama-cli session with the original b13743 Metal backend."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from llama_release import ROOT, QWEN15, QWEN7, check, metal_options, options, prepare  # noqa: E402

INPUTS = ROOT/'target/llama'
QWEN = 'qwen2.5-0.5b-instruct-q4_k_m.gguf'
SMOL = 'SmolLM2-135M-Instruct-Q4_K_M.gguf'
CLI = 'llama-cli'


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument('--interactive', action='store_true', help='type a line at each prompt, /exit to quit')
    source.add_argument('--stdin-file', type=Path, help='UTF-8 turns ending in /exit, up to 1 MiB')
    source.add_argument('--prompt', help='send one message as a command-line argument and exit')
    p.add_argument('--archive', type=Path, default=INPUTS/'llama-b13743-bin-macos-arm64.tar.gz')
    p.add_argument('--model', type=Path, default=INPUTS/QWEN, help='Qwen2.5 0.5B, 1.5B, 7B (first shard) or SmolLM2 135M Q4_K_M')
    p.add_argument('--mode', choices=('simd', 'shared', 'cpu'), default='simd')
    p.add_argument('--msl-default', choices=('3.0', '3.1'), help='use an exact Xcode Metal manifest')
    p.add_argument('--metal-manifest', type=Path, help='local manifest from build_llama_metal.py')
    p.add_argument('--manifest-sha256', help='trusted SHA-256 of the Metal manifest')
    p.add_argument('--simd-matrix', action='store_true', help='request SIMD-group matrices on the GPU')
    p.add_argument('--flash-attention', action='store_true', help='use fused Metal 3.1 attention')
    p.add_argument('--bf16-kv', action='store_true', help='request BF16 KV storage with a matching MSL 3.1 manifest')
    p.add_argument('--tokens', type=int, default=32, help='maximum generated tokens per turn (default 32)')
    p.add_argument('--context', type=int, default=256, help='context tokens (default 256)')
    p.add_argument('--timeout', type=int, default=900, help='session seconds including input (default 900)')
    p.add_argument('--gpu', default='', help='Vulkan adapter index or name substring')
    p.add_argument('--engine', type=Path, default=ROOT/'target/guest-engine/vectors')
    p.add_argument('--backend', type=Path, default=ROOT/'target/multi-draw/release/reverse_molten.dll')
    p.add_argument('--out', type=Path, default=INPUTS/'console', help='directory for verified guest binaries')
    p.add_argument('--report', type=Path, help='optional new local JSON launcher report')
    p.add_argument('--cache', action='store_true', help='reuse trusted local Metal and Vulkan caches under --out')
    p.add_argument('--local-shared', action='store_true',
                   help='prefer CPU-mapped GPU memory for large shared buffers on discrete GPUs')
    return p


def stage(opts):
    """Publish a complete verified set, or verify all the files already present."""
    directory = opts.out/'bin'
    if directory.exists():
        prepare(opts.archive, opts.model, directory, True, CLI)
        return
    opts.out.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=opts.out) as work:
        stage_dir = Path(work)/'bin'
        prepare(opts.archive, opts.model, stage_dir, False, CLI)
        stage_dir.rename(directory)


def arguments(opts):
    check(opts.model.name in (QWEN, QWEN15, QWEN7, SMOL), 'choose a supported Qwen2.5 or SmolLM2 instruction model')
    check(1 <= opts.timeout <= 86400, 'timeout must be 1 to 86400 seconds')
    check(128 <= opts.context <= 4096 and 1 <= opts.tokens <= 1024 and opts.tokens < opts.context,
          'use 128 to 4096 context tokens and 1 to 1024 output tokens below the context size')
    check(not (opts.simd_matrix or opts.msl_default) or opts.mode == 'simd',
          'matrix and Xcode profiles require --mode simd')
    check(not (opts.flash_attention or opts.bf16_kv) or (opts.simd_matrix and opts.msl_default == '3.1'),
          'Flash Attention and BF16 KV require --simd-matrix and an MSL 3.1 manifest')
    check(not (opts.msl_default or opts.simd_matrix) or opts.model.name in (QWEN, QWEN15, QWEN7),
          'these Metal profiles require a supported Qwen2.5 model')
    args = options(opts, opts.mode, CLI, trace=False, timeout=opts.timeout, bf16=opts.bf16_kv)
    if opts.simd_matrix:
        args[args.index('--experimental-family')+1] = '7'
    host = ['--guest-loopback', *metal_options(opts)]
    if opts.report is not None:
        check(opts.report.suffix.lower() == '.json' and not opts.report.exists() and not opts.report.is_symlink(),
              'choose a new JSON report')
        host.extend(['--report', str(opts.report)])
    if opts.interactive:
        host.append('--stdin-lines')
    elif opts.stdin_file is not None:
        check(opts.stdin_file.is_file() and opts.stdin_file.stat().st_size <= 1 << 20,
              'expected an input file up to 1 MiB')
        with opts.stdin_file.open('rb') as stream:
            raw = stream.read((1 << 20)+1)
        check(len(raw) <= 1 << 20, 'expected an input file up to 1 MiB')
        text = raw.decode('utf-8').replace('\r\n', '\n')
        check('\r' not in text and text.removesuffix('\n').split('\n')[-1] == '/exit',
              'use UTF-8 lines ending in /exit')
        host.extend(['--stdin-file', str(opts.stdin_file)])
    else:
        check(opts.prompt and opts.prompt.strip(), 'expected a nonempty message')
    args[1:1] = host
    args.extend(['-ngl', '0' if opts.mode == 'cpu' else '99', '--simple-io', '-t', '1', '--temp', '0',
                 '--seed', '42', '-c', str(opts.context), '-fa', 'on' if opts.flash_attention else 'off',
                 '-n', str(opts.tokens)])
    if opts.bf16_kv:
        args.extend(['--cache-type-k', 'bf16', '--cache-type-v', 'bf16'])
    if opts.prompt is not None:
        args.extend(['--single-turn', '--no-warmup', '-p', opts.prompt])
    return args


def main(argv=None):
    opts = parser().parse_args(argv)
    try:
        cmd = [sys.executable, '-I', '-B', '-u', str(ROOT/'congeal.py'), *arguments(opts)]
        for path, what in ((opts.engine/'unicorn.dll', 'ARM64 engine'), (opts.backend, 'Vulkan backend'),
                           (ROOT/'pebble-lab/build/libc++.1.dylib', 'guest libc++'),
                           (opts.archive, 'macOS b13743 archive'), (opts.model, 'instruction model')):
            check(path.is_file(), 'missing '+what+' (see docs/Llama-Metal.md)')
        stage(opts)
        env = os.environ.copy()
        if opts.local_shared:
            env['RM_LOCAL_SHARED'] = '1'
        if opts.cache:
            env.setdefault('RM_METALLIB_CACHE', str((opts.out/'metal-cache').resolve()))
            env.setdefault('RM_PIPELINE_CACHE', str((opts.out/'pipeline-cache').resolve()))
        return subprocess.run(cmd, timeout=opts.timeout+15, env=env).returncode
    except subprocess.TimeoutExpired:
        print('Congeal | llama-cli exceeded the session timeout', file=sys.stderr)
        return 124
    except KeyboardInterrupt:
        return 130
    except UnicodeError:
        print('Congeal | expected UTF-8 input', file=sys.stderr)
    except (OSError, tarfile.TarError):
        print('Congeal | cannot prepare local files or start the guest', file=sys.stderr)
    except ValueError as exc:
        print('Congeal | '+str(exc), file=sys.stderr)
    return 125


if __name__ == '__main__':
    raise SystemExit(main())
