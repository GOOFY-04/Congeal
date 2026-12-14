"""Opt-in Apple runtime compiler for trusted guests, with explicit MSL versions."""

import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from image import require

OPTIMIZATIONS = (
    '-O1',
    '-Os',
    '-O2',
    '-O3',
    '-O0',
    '-O3 -funroll-loops',
    '-O2 -fno-unroll-loops',
    '-O2 -fno-slp-vectorize -fno-vectorize',
    '-O2 -fno-inline-functions',
    '-O3 -finline-functions -funroll-loops',
)


def compile_library(vm, device, source, options, error, optimization=None):
    requested = options.get('languageVersion', 0) or 0x20003
    # Opt-in compatibility experiment. No edits to the original source.
    v = min(requested, vm.msl_ceiling) if vm.msl_ceiling else requested
    major, minor = v >> 16, v & 65535
    fast = bool(options.get('fastMathEnabled', 1))
    require(not options.get('preprocessorMacros'), 'compile options macros unsupported')
    require(0 < len(source) <= 4 << 20, 'bad MSL input size')
    tag = ('-std=macos-metal' if major < 3 else '-std=metal') + f'{major}.{minor}'
    record = dict(
        version=f'{major}.{minor}',
        bytes=len(source),
        fastMath=fast,
        sha256=hashlib.sha256(source).hexdigest(),
        accepted=False,
    )
    vm.compilations.append(record)
    if vm.msl_progress and len(vm.compilations) % 25 == 0:
        print(
            f'MSL requests {len(vm.compilations)}, compute {len(vm.pipeline.compute)}, '
            f'render {len(vm.pipeline.pipelines)}, draws {vm.encoder.completed_draws}, '
            f'presents {vm.encoder.presented}',
            flush=True,
        )
    record['requestedVersion'] = f'{requested >> 16}.{requested & 65535}'
    if v != requested:
        record['compatibilityMode'] = True
    tool = Path(os.environ.get('RM_METAL_BIN', r'C:\Program Files\Metal Developer Tools\macos\bin'))
    require(tool.is_absolute(), 'expected absolute Metal tool directory')
    require(major in (1, 2, 3, 4) and minor <= 9, 'invalid MSL version')
    if optimization:
        require(optimization in OPTIMIZATIONS, 'unknown optimization')
        record['optimization'] = optimization
    key = (record['sha256'], v, fast, optimization)
    data = vm.msl_cache.get(key)
    if data is None:
        with tempfile.TemporaryDirectory(prefix='reverse-molten-') as temp:
            src = Path(temp) / 'shader.metal'
            src.write_bytes(source)
            for cmd in (
                [
                    tool / 'metal.exe',
                    tag,
                    '-target',
                    'air64-apple-macosx13.0',
                    *(optimization.split() if optimization else []),
                    '-ffast-math' if fast else '-fno-fast-math',
                    '-c',
                    'shader.metal',
                    '-o',
                    'shader.air',
                ],
                [tool / 'metallib.exe', 'shader.air', '-o', 'shader.metallib'],
            ):
                result = subprocess.run(
                    cmd,
                    cwd=temp,
                    capture_output=True,
                    timeout=45,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                if result.returncode:
                    reason = result.stderr.decode(errors='replace')[:4096]
                    record['error'] = reason.splitlines()[0][:200] if reason else 'compiler failed'
                    if error:
                        failure = vm.obj(
                            'NSError', dict(domain='MTLLibraryErrorDomain', code=3, reason=reason), True
                        )
                        vm.abi.put(error, 'Q', failure)
                    return 0
            data = (Path(temp) / 'shader.metallib').read_bytes()
            if len(vm.msl_cache) < 128:
                vm.msl_cache[key] = data
    handle = vm.metal.checked(vm.metal.library(device, data, len(data), 0))
    record.update(accepted=True, libraryBytes=len(data))
    if error:
        vm.abi.put(error, 'Q', 0)
    ptr = vm.obj('MTLLibrary', handle)
    if vm.msl_progress:
        vm.library_records[ptr] = record
    if vm.msl_retry and not optimization:
        vm.library_sources[ptr] = (source, options.copy(), record['sha256'])
    return ptr


def retry_compute(vm, device, fn, build, reason):
    # Ask the compiler for other legal lowerings of identical MSL. Preserve
    # the requested math mode and fail closed if the translator rejects all.
    failure = dict(stage='compute', function=vm.metal_functions[fn], reason=reason, attempts=[])
    if fn in vm.function_records:
        failure['sha256'] = vm.function_records[fn]['sha256']
        print(f"Pipeline failed {failure['sha256'][:16]} {reason[:300]}", flush=True)
    vm.pipeline_failures.append(failure)
    if fn not in vm.function_sources or 'Lowering(Access)' not in reason:
        return 0
    source, options, failure['sha256'] = vm.function_sources[fn]
    for level in OPTIMIZATIONS:
        attempt = dict(optimization=level, accepted=False)
        failure['attempts'].append(attempt)
        try:
            lib = compile_library(vm, device, source, options, 0, level)
            if not lib:
                attempt['error'] = 'compiler failed'
                continue
            try:
                shader = vm.metal.checked(
                    vm.metal.function(vm.handle(lib, 'MTLLibrary'), failure['function'].encode())
                )
                try:
                    pipeline = build(shader)
                    if pipeline:
                        attempt['accepted'] = True
                        return pipeline
                    attempt['error'] = vm.pipeline._error()
                finally:
                    vm.metal.destroy(shader)
            finally:
                vm.ref(lib, -1)
        except RuntimeError as exc:
            attempt['error'] = str(exc)[:512]
    return 0
