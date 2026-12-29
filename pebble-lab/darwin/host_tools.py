"""Probe host tools without side effects and build requested helpers on demand."""
import hashlib
import importlib.util
from pathlib import Path
import platform
import shutil
import sys
import subprocess
import tempfile

from msl import compiler_directory


HELPER_HEADERS = {'guest_gate': 'guest_arena.h', 'slice_clock': 'slice_pool.h'}


def helper_path(source):
    digest = hashlib.sha256(source.read_bytes())
    if source.suffix == '.c' and source.stem in HELPER_HEADERS:
        digest.update(source.with_name(HELPER_HEADERS[source.stem]).read_bytes())
    key = digest.hexdigest()[:16]
    return source.parents[1] / 'build' / f'{source.stem.replace("_", "-")}-{key}.dll'


def build_helper(source):
    path = helper_path(source)
    directory = path.parent
    if not path.is_file():
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as td:
            out = Path(td) / path.name
            subprocess.run(['gcc.exe', '-std=c11', '-O3', '-Wall', '-Wextra', '-shared',
                            str(source), '-o', str(out)], check=True, timeout=60,
                           creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                out.rename(path)
            except FileExistsError:
                pass
    return path


def helper_status(name):
    source = Path(__file__).resolve().with_name(name + '.c')
    if not source.is_file() or (name in HELPER_HEADERS and not source.with_name(HELPER_HEADERS[name]).is_file()):
        return 'source-missing'
    if helper_path(source).is_file():
        return 'cached'
    return 'build-on-demand' if shutil.which('gcc.exe') else 'gcc-missing'


def shared_engine_available(*, sparse=False):
    """Check the selected engine for the shared ARM64 worker ABI."""
    from unicorn.unicorn_py3.unicorn import uclib
    if sparse and not (hasattr(uclib, 'congeal_touch_v1') and hasattr(uclib, 'congeal_sync_v2')):
        return False
    return all(hasattr(uclib, f'congeal_{name}_v1') for name in (
        'worker', 'group', 'sync', 'generation', 'imports', 'slice', 'yield', 'import_data'))


def probe(cpu, backend, cxx, gpu):
    """CPU and GPU probes are independent. Never include raw loader errors."""
    host = dict(windowsX64=sys.platform == 'win32' and sys.maxsize > 2**32
                and platform.machine().lower() in ('amd64', 'x86_64'),
                python='.'.join(map(str, sys.version_info[:3])), pythonSupported=sys.version_info >= (3, 11))
    result = dict(schema=1, host=host, cpu=dict(ready=False), vulkan=dict(ready=False))
    try:
        u, digest = cpu()
        # Execute two synthetic ARM64 instructions, with no application code.
        from unicorn.arm64_const import UC_ARM64_REG_X0
        uc = u.Uc(u.UC_ARCH_ARM64, u.UC_MODE_ARM)
        uc.mem_map(0x10000, 0x1000)
        uc.mem_write(0x10000, bytes.fromhex('400580d2 00040091'))  # mov x0,#42; add x0,x0,#1
        uc.emu_start(0x10000, 0x10008, count=2)
        result['cpu'] = dict(ready=u.__version__ == '2.1.4' and uc.reg_read(UC_ARM64_REG_X0) == 43,
                             version=u.__version__, engineSha256=digest)
    except Exception as exc:
        result['cpu']['error'] = 'engine-selection' if isinstance(exc, ValueError) else 'load-or-execute'
    try:
        metal = backend()
        device = metal.pick(gpu)
        try:
            result['vulkan'] = dict(ready=True, index=metal.index, name=metal.name(device).decode('utf-8'))
        finally:
            metal.destroy(device)
    except Exception as exc:
        result['vulkan']['error'] = 'no-matching-device' if isinstance(exc, RuntimeError) else 'load-backend'
    directory = compiler_directory()
    result['timedSlices'] = helper_status('slice_clock')
    result['optional'] = dict(nativeImports=helper_status('guest_gate'), guestLibcxx=cxx.is_file(),
                              pillow=importlib.util.find_spec('PIL') is not None,
                              mslCompiler=directory.is_absolute() and all(
                                  (directory / name).is_file() for name in ('metal.exe', 'metallib.exe')))
    result['optional']['sharedWorkers'] = bool(
        result['cpu']['ready'] and result['optional']['nativeImports'] in ('cached', 'build-on-demand')
        and shared_engine_available())
    result['optional']['sparseWorkers'] = bool(
        result['optional']['sharedWorkers'] and shared_engine_available(sparse=True))
    result['ready'] = (host['windowsX64'] and host['pythonSupported'] and result['cpu']['ready']
                       and result['vulkan']['ready'] and result['timedSlices'] in ('cached', 'build-on-demand'))
    return result
