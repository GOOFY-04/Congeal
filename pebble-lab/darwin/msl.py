"""Opt-in Apple runtime compiler for trusted guests, with explicit MSL versions.

RM_METALLIB_CACHE must name an absolute, trusted, local directory. Checksums
detect damage, not malicious replacement. No cache directory is used by default.
"""

from functools import lru_cache
import hashlib
import json
import math
import os
import re
from pathlib import Path
import subprocess
import tempfile
from image import require

TARGET = 'air64-apple-macosx13.0'
TARGET_14 = 'air64-apple-macosx14.0'
_CACHE_MAGIC = b'RMMLIB\x01\0'
_MAX_METALLIB = 32 << 20


def compiler_directory():
    default = Path(os.environ.get('ProgramFiles', '')) / 'Metal Developer Tools/macos/bin'
    return Path(os.environ.get('RM_METAL_BIN', default))


def local_directory(value, name='RM_METALLIB_CACHE'):
    path = Path(value)
    require(
        path.is_absolute() and not path.drive.startswith('\\\\') and not value.startswith('//'),
        name + ' requires an absolute local directory',
    )
    if os.name == 'nt':
        import ctypes

        # Exclude mapped network shares as well as UNC and device paths.
        def local(candidate):
            require(
                not candidate.drive.startswith('\\\\')
                and ctypes.windll.kernel32.GetDriveTypeW(candidate.anchor) in (2, 3, 6),
                name + ' requires a local drive',
            )

        local(path)
        path = path.resolve()
        local(path)
    return path


def _cache_dir(value):
    return local_directory(value)


@lru_cache(maxsize=8)
def _exe_digest(path, stat_key):
    # Avoid rereading both large compiler executables on every shader request.
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint(tool):
    signature = []
    for name in ('metal.exe', 'metallib.exe'):
        path = tool / name
        s = path.stat()
        signature.append((name, _exe_digest(path, (s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns))))

    # Windows DLLs sit next to the compiler. The Metal headers and target
    # libraries sit in the adjacent lib/clang tree. Never serialize host paths.
    # scandir provides cached Windows timestamps and sizes in one directory
    # query, avoiding a separate file open per header on every compilation.
    def scan(directory, prefix, recursive):
        with os.scandir(directory) as entries:
            for entry in sorted(entries, key=lambda item: os.path.normcase(item.name)):
                label = prefix + entry.name
                if recursive and entry.is_dir(follow_symlinks=False):
                    scan(entry.path, label + '/', True)
                elif entry.is_file() and (recursive or entry.name.lower().endswith(('.dll', '.lib', '.a'))):
                    s = entry.stat()
                    signature.append((label, s.st_size, s.st_mtime_ns))

    scan(tool, 'bin/', False)
    lib = tool.parent / 'lib'
    if lib.is_dir():
        scan(lib, 'lib/', True)
    return signature


def _cache_entry(directory, commands, source_hash):
    flags = [cmd[1:] for cmd in commands]
    signature = _fingerprint(commands[0][0].parent)
    payload = json.dumps([source_hash, flags, signature], separators=(',', ':')).encode()
    key = hashlib.sha256(_CACHE_MAGIC + payload).digest()
    return directory / (key.hex() + '.rmmlib'), key


def _valid_library(data):
    return (
        24 <= len(data) <= _MAX_METALLIB
        and data[:4] == b'MTLB'
        and int.from_bytes(data[16:24], 'little') == len(data)
    )


def _read_entry(path, key):
    try:
        if not path.is_file():
            return None
        with path.open('rb') as stream:
            size = os.fstat(stream.fileno()).st_size - len(_CACHE_MAGIC) - 64
            if not 24 <= size <= _MAX_METALLIB:
                return None
            if stream.read(len(_CACHE_MAGIC) + 32) != _CACHE_MAGIC + key:
                return None
            digest = stream.read(32)
            data = stream.read(size + 1)
        if len(data) == size and _valid_library(data) and hashlib.sha256(data).digest() == digest:
            return data
    except OSError:
        pass
    return None


def _write_entry(path, key, data):
    if not _valid_library(data):
        return
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(_CACHE_MAGIC + key + hashlib.sha256(data).digest())
            stream.write(data)
        os.replace(temporary, path)
    except OSError:
        # A read-only cache or a competing writer must not break compilation.
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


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


def macro_definitions(vm, dictionary):
    """Convert a guest macro table into a bounded, deterministic argument list."""
    if not dictionary:
        return ()
    entries = vm.handle(dictionary, 'NSDictionary')
    require(len(entries) <= 128, 'too many Metal preprocessor macros')
    result = []
    for key, value in entries.items():
        require(isinstance(key, str) and re.fullmatch('[A-Za-z_][A-Za-z_0-9]{0,126}', key),
                'invalid Metal preprocessor macro name')
        if isinstance(value, int):
            item = vm.objects.get(value)
            require(item and item[0] in ('NSNumber', 'NSString'), 'invalid Metal preprocessor macro object')
            value = item[1]
        if isinstance(value, (int, bool)):
            value = str(int(value))
        if isinstance(value, float) and math.isfinite(value):
            value = repr(value)
        require(isinstance(value, str) and len(value) <= 512 and all(' ' <= ch <= '~' for ch in value)
                and not value.endswith('\\'), 'invalid Metal preprocessor macro value')
        # One argument starting with -D per identifier. No shell, response
        # file or guest-selected compiler option.
        result.append(f'-D{key}={value}')
    require(sum(len(arg) for arg in result) <= 8192, 'Metal preprocessor definitions too long')
    return tuple(sorted(result))


def macro_digest(definitions):
    return hashlib.sha256(b'\0'.join(s.encode() for s in definitions)).hexdigest()


def preinclude(source):
    if (re.search(rb'^\s*#\s*(include|import)\s*[<"]metal_stdlib[>"]', source, re.M)
            or not re.search(rb'\b(kernel|vertex|fragment|metal)\b', source)):
        return None
    if re.search(rb'\busing\s+namespace\s+metal\s*;', source):
        return 'metal_stdlib'
    return 'online-stdlib-v1.h'


def compile_flags(source, version, fast, definitions, optimization=None, *, invariant=False, target=None):
    if target is None:
        target = TARGET
    require(target == TARGET or (target == TARGET_14 and version == '3.1'), 'unsupported offline AIR target')
    header = preinclude(source)
    standard = ('-std=macos-metal' if int(version.split('.')[0]) < 3 else '-std=metal') + version
    return [standard, '-target', target, *definitions, *(['-include', header] if header else []),
            *(optimization.split() if optimization else []), '-ffast-math' if fast else '-fno-fast-math',
            *(['-fpreserve-invariance'] if invariant else []), '-c', 'shader.metal', '-o', 'shader.air']


def write_source(directory, source):
    if preinclude(source) == 'online-stdlib-v1.h':
        (directory/'online-stdlib-v1.h').write_bytes(b'#include <metal_stdlib>\nusing namespace metal;\n')
    (directory/'shader.metal').write_bytes(source)


def compile_library(vm, device, source, options, error, optimization=None):
    requested = options.get('languageVersion', 0) or getattr(vm, 'msl_default', 0x20003)
    # Opt-in compatibility experiment. No edits to the original source.
    v = min(requested, vm.msl_ceiling) if vm.msl_ceiling else requested
    major, minor = v >> 16, v & 65535
    fast = bool(options.get('fastMathEnabled', 1))
    definitions = options.get('macroDefinitions')
    if definitions is None:
        definitions = macro_definitions(vm, options.get('preprocessorMacros'))
    require(0 < len(source) <= 4 << 20, 'bad MSL input size')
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
    require(major in (1, 2, 3, 4) and minor <= 9, 'invalid MSL version')
    if optimization:
        require(optimization in OPTIMIZATIONS, 'unknown optimization')
        record['optimization'] = optimization
    key = (record['sha256'], v, fast, optimization)
    if definitions:
        record['macroCount'] = len(definitions)
        record['macroSha256'] = macro_digest(definitions)
        key += (record['macroSha256'],)
    capture = getattr(vm, 'msl_capture', None)
    invariant = bool(options.get('preserveInvariance', 0))
    if invariant:
        require(capture is None, 'source capture does not encode preserveInvariance')
        key += ('preserveInvariance',)
        record['preserveInvariance'] = True
    if capture is not None and not optimization:
        record['captureIndex'] = capture.add(source, record['requestedVersion'], fast, definitions)
    if getattr(vm, 'manifest_cache', None) is not None:
        # The selected manifest is authoritative for this run. Never fall
        # through to the local compiler or a different cached variant.
        if key not in vm.manifest_cache:
            record['manifestMiss'] = True
            raise ValueError('no exact precompiled Metal library for request')
        record['manifestHit'] = True
        vm.msl_cache[key] = vm.manifest_cache[key]
    # Metal's online frontend supplies standard declarations to source-only
    # kernels. The offline Windows frontend needs an explicit pre-include.
    # Keep both the guest source and its digest intact. Include flags are
    # part of the on-disk cache key.
    commands = ()
    if not record.get('manifestHit'):
        tool = compiler_directory()
        require(tool.is_absolute(), 'expected absolute Metal tool directory')
        flags = compile_flags(source, record['version'], fast, definitions, optimization, invariant=invariant)
        if '-include' in flags:
            record['implicitStdlib'] = True
        commands = (
            [tool / 'metal.exe', *flags],
            [tool / 'metallib.exe', 'shader.air', '-o', 'shader.metallib'],
        )
    directory = os.environ.get('RM_METALLIB_CACHE')
    entry = None
    if directory:
        record['diskCacheHit'] = False
        # Explicitly preloaded libraries (e.g. trusted Xcode artifacts) keep
        # priority. Never write them into an Apple Windows compiler cache.
        if key not in vm.msl_cache:
            try:
                entry = _cache_entry(_cache_dir(directory), commands, record['sha256'])
                key += (entry[1],)
            except OSError:
                entry = None
    data = vm.msl_cache.get(key)
    if data is None and entry:
        data = _read_entry(*entry)
        record['diskCacheHit'] = data is not None
    compiled = data is None
    if compiled:
        require(commands, 'missing compiler for Metal request')
        with tempfile.TemporaryDirectory(prefix='reverse-molten-') as temp:
            write_source(Path(temp), source)
            for cmd in commands:
                result = subprocess.run(
                    cmd,
                    cwd=temp,
                    capture_output=True,
                    timeout=45,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                if result.returncode:
                    reason = result.stderr.decode(errors='replace')[:4096]
                    # Keep detailed diagnostics inside the guest, not in a
                    # published compilation record with source text or paths.
                    record['error'] = f'{cmd[0].name} failed ({result.returncode})'
                    if error:
                        failure = vm.obj(
                            'NSError', dict(domain='MTLLibraryErrorDomain', code=3, reason=reason), True
                        )
                        vm.abi.put(error, 'Q', failure)
                    return 0
            data = (Path(temp) / 'shader.metallib').read_bytes()
    handle = vm.metal.checked(vm.metal.library(device, data, len(data), 0))
    if compiled and entry:
        _write_entry(*entry, data)
    if len(vm.msl_cache) < 128:
        vm.msl_cache[key] = data
    record.update(accepted=True, libraryBytes=len(data))
    if error:
        vm.abi.put(error, 'Q', 0)
    ptr = vm.obj('MTLLibrary', handle)
    if getattr(vm, 'pipeline', None):
        vm.pipeline.remember_library(ptr, data)
    if capture is not None or vm.msl_progress or getattr(vm, 'trace_launches', False):
        vm.library_records[ptr] = record
    if vm.msl_retry and not optimization:
        # A delayed retry can run after both the options and its dictionary
        # have been released. Preserve the exact compiler inputs by value.
        retry = dict(options, macroDefinitions=definitions)
        retry.pop('preprocessorMacros', None)
        vm.library_sources[ptr] = (source, retry, record['sha256'])
    return ptr


def retry_compute(vm, device, fn, build, reason):
    # Ask the compiler for other legal lowerings of identical MSL. Preserve
    # the requested math mode and fail closed if the translator rejects all.
    failure = dict(stage='compute', function=vm.metal_functions[fn], reason=reason, attempts=[])
    if fn in vm.function_records:
        failure['sha256'] = vm.function_records[fn]['sha256']
        print(f'Pipeline failed {failure["sha256"][:16]} {reason[:300]}', flush=True)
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
