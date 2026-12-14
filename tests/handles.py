"""Independent MSL resource selection pipeline tests. No GPU dispatch or timing."""

from pathlib import Path
import argparse
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from runtime import Darwin
from msl import compile_library


def exercise(vm, metallib=None):
    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    native = vm.handle(device, 'MTLDevice')
    print(vm.metal.name(native).decode())
    err = vm.alloc(8)
    if metallib:
        data = metallib.read_bytes()
        lib = vm.obj('MTLLibrary', vm.metal.checked(vm.metal.library(native, data, len(data), 0)))
    else:
        code = Path(__file__).with_suffix('.metal').read_bytes()
        lib = compile_library(vm, native, code, {'languageVersion': 0x20003}, err)
        if not lib:
            raise RuntimeError(vm.handle(vm.abi.get(err), 'NSError')['reason'])
    passed = 0
    failures = []
    for entry in (
        'single',
        'indexed',
        'combined',
        'selected',
        'selected_color',
        'selected_index',
        'shadows',
        'argument_buffer',
    ):
        shader = vm.message(lib, vm.objc.sel('newFunctionWithName:'), vm.kit.nsstring(entry), 0)
        state = vm.pipeline.send(device, 'newComputePipelineStateWithFunction:error:', (shader, err))
        if state:
            passed += 1
            print(entry, 'PASS')
        else:
            reason = vm.handle(vm.abi.get(err), 'NSError')['reason']
            print(entry, 'FAIL', reason)
            failures.append(entry)
    print(f'{passed} passed, {len(failures)} failed')
    return 1 if failures else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT / 'pebble-lab/build/PebbleProbe.app')
    parser.add_argument('--strict', action='store_true', help='Compatibility flag. All checks are strict.')
    parser.add_argument('--metallib', type=Path, help='Precompiled handles.metal library')
    args = parser.parse_args()
    vm = Darwin(args.guest, diagnostic=True, frameworks=True)
    try:
        sys.exit(exercise(vm, args.metallib))
    finally:
        vm.close()
