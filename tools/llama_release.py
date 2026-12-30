"""Pinned upstream ARM64 llama.cpp archive and shared launcher arguments."""
import hashlib
from pathlib import Path
import tarfile

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = 'fb427cec41ab9f33b0be11c321cf532b4e469b486a2db37fcaff3ae5c09f313d'
CLI = 'llama-completion'
LIBS = [f'lib{x}.dylib' for x in ('llama-completion-impl', 'llama-common.1', 'llama.1', 'ggml.1',
                                'ggml-cpu.1', 'ggml-blas.1', 'ggml-metal.1', 'ggml-rpc.1', 'ggml-base.1')]
SMALL = 'stories260K.gguf'
QWEN15 = 'qwen2.5-1.5b-instruct-q4_k_m.gguf'
QWEN7 = 'qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf'
QWEN7_TAIL = 'qwen2.5-7b-instruct-q4_k_m-00002-of-00002.gguf'
MODEL_SHA = {
    QWEN7:
        'dfce12e3862a5283ccfb88221b48480e58745165de856439950d0f22590580db',
    QWEN7_TAIL:
        '539cf93f78e887edea1c04e2d7d8cdaca9d01dae9c9025bcb8accbe29df3d72a',
    'stories260K.gguf':
        '270cba1bd5109f42d03350f60406024560464db173c0e387d91f0426d3bd256d',
    'stories15M-q4_0.gguf':
        '66967fbece6dbe97886593fdbb73589584927e29119ec31f08090732d1861739',
    'stories15M-q8_0.gguf':
        '2eda49203f2f044f3dddf29a7dd7cc861ef5a0340f518a19613d73ba6d9c06b6',
    'SmolLM2-135M-Instruct-Q4_K_M.gguf':
        '2e8040ceae7815abe0dcb3540b9995eaa1fa0d2ca9e797d0a635ae4433c68c2d',
    'qwen2.5-0.5b-instruct-q4_k_m.gguf':
        '74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db',
    QWEN15:
        '6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e',
}


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def libraries(cli):
    if cli == 'llama-cli':
        return ['libllama-cli-impl.dylib', 'libllama-server-impl.dylib', 'libmtmd.1.dylib', *LIBS[1:]]
    check(cli in (CLI, 'llama-perplexity', 'llama-bench'), 'unexpected llama utility')
    return [name.replace(CLI, cli) for name in LIBS]


def model_parts(model):
    return [model, model.with_name(QWEN7_TAIL)] if model.name == QWEN7 else [model]


def prepare(archive, model, folder, verify, cli=CLI, *, also=()):
    check(digest(archive) == ARCHIVE, 'expected b13743 macOS arm64 archive')
    check(model.name != QWEN7_TAIL, 'choose the first GGUF shard')
    for part in model_parts(model):
        expected = MODEL_SHA.get(part.name)
        check(expected and part.is_file() and digest(part) == expected, 'missing or unexpected GGUF file or shard')
    if not verify:
        folder.mkdir(parents=True, exist_ok=False)
    names = [cli, *libraries(cli)]
    files = dict.fromkeys(names)
    for extra in also:
        files.update(dict.fromkeys([extra, *libraries(extra)]))
    with tarfile.open(archive, 'r:gz') as tar:
        for name in files:
            # The hashed upstream release contains versioned symlinks. Read
            # their in-archive targets and materialize regular files on Windows.
            with tar.extractfile('llama-b13743/' + name) as src:
                data = src.read()
            if not verify:
                with (folder/name).open('xb') as dst:
                    dst.write(data)
            sha = hashlib.sha256(data).hexdigest()
            check(sha == digest(folder/name), 'guest file differs from release')
            files[name] = sha
    return [*(files[name] for name in names), digest(ROOT/'pebble-lab/build/libc++.1.dylib')]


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


def options(opts, mode, cli=CLI, *, trace=True, timeout=600, bf16=False):
    directory = getattr(opts, 'guest_bin', opts.out/'bin')
    command = ['run', '--gpu', opts.gpu,
               '--engine', str(opts.engine), '--backend', str(opts.backend), '--native-imports',
               '--guest-macos', '14.0', '--timeout', str(timeout), '--high-qos', '--prefer-performance-cores',
               '--input', str(opts.model)]
    if opts.model.name == QWEN7:
        command.extend(['--input', str(opts.model.with_name(QWEN7_TAIL)),
                        '--map-mib', '6144', '--vm-region-mib', '2048',
                        '--buffer-mib', '6144', '--large-mib', '5632'])
    if trace:
        command.extend(['--report', str(opts.out/(mode+'.json')), '--digest-transfers', '--grid-runs'])
    for lib in libraries(cli):
        command.extend(['--library', str(directory/lib)])
    if opts.model.name != SMALL and not bf16:
        command.extend(['--guest-env', 'GGML_METAL_BF16_DISABLE=1'])
    if mode == 'simd':
        command.extend(['--experimental-family', '5001'])
    if mode in ('shared', 'simd'):
        command.extend(['--guest-env', 'GGML_METAL_SHARED_BUFFERS_ENABLE=1'])
    args = [*command, str(directory/cli), '--', '-m', '/Inputs/' + opts.model.name]
    if opts.model.name == QWEN7:
        # Keep both GGUF shards intact. Stream tensors into the buffers
        # allocated by llama.cpp instead of borrowing overlapping views.
        args.extend(['--load-mode', 'none', '--lazy-mode', 'off'])
    if opts.model.name in (QWEN15, QWEN7):
        # The optional CPU_REPACK copy would request a single 934 MiB
        # allocation. Keep all three controls on the mounted Q4_K_M weights.
        args.extend(['--repack', '0'] if cli == 'llama-bench' else ['--no-repack'])
    return args
