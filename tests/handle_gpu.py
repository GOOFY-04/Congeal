"""Dispatch independent handle-selection kernels and verify every float on Vulkan."""

import argparse
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))


def exercise(vm, metallib, source_path, cases, sampler_count, fixed_nearest):
    from image import require
    from msl import compile_library

    def send(p, selector, *args):
        return vm.dispatch(False, p, vm.objc.sel(selector), *args, *([0] * (6 - len(args))))

    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    native = vm.handle(device, 'MTLDevice')
    error = vm.alloc(8)
    print(vm.metal.name(native).decode(), metallib or 'local MSL 2.3')
    if metallib:
        data = metallib.read_bytes()
        lib = vm.obj('MTLLibrary', vm.metal.checked(vm.metal.library(native, data, len(data), 0)))
    else:
        source = source_path.read_bytes()
        lib = compile_library(vm, native, source, {'languageVersion': 0x20003}, error)
        if not lib:
            raise RuntimeError(vm.handle(vm.abi.get(error), 'NSError')['reason'])

    # Use exact binary fractions in RGBA16Float. At u=0.5 nearest takes the
    # right texel and linear averages both. The channels identify the slot.
    desc = send(
        vm.objc.cls('MTLTextureDescriptor'),
        'texture2DDescriptorWithPixelFormat:width:height:mipmapped:',
        115,
        2,
        1,
        0,
    )
    region = vm.bytes(struct.pack('<6Q', 0, 0, 0, 2, 1, 1))
    textures = []
    for slot in range(1 + max(max(slots) for slots in cases.values())):
        texture = send(device, 'newTextureWithDescriptor:', desc)
        texels = struct.pack('<8e', slot, 0, 0, 1, slot, 1, slot + 1, 1)
        send(texture, 'replaceRegion:mipmapLevel:withBytes:bytesPerRow:', region, 0, vm.bytes(texels), 16)
        textures.append(texture)

    samplers = []
    for linear in (0, 1):
        sampler = send(vm.objc.cls('MTLSamplerDescriptor'), 'new')
        send(sampler, 'setMinFilter:', linear)
        send(sampler, 'setMagFilter:', linear)
        state = send(device, 'newSamplerStateWithDescriptor:', sampler)
        require(state, 'sampler creation failed')
        samplers.append(state)

    queue = send(device, 'newCommandQueue')
    groups = vm.bytes(struct.pack('<3Q', 1, 1, 1))
    failures = []
    for entry, slots in cases.items():
        require(set(slots) == set(range(max(slots) + 1)), f'{entry} must visit each slot')
        threads = vm.bytes(struct.pack('<3Q', len(slots), 1, 1))
        size = 16 * len(slots)
        shader = send(lib, 'newFunctionWithName:', vm.kit.nsstring(entry))
        kernel = send(device, 'newComputePipelineStateWithFunction:error:', shader, error)
        if not kernel:
            failures.append(entry + ': ' + vm.handle(vm.abi.get(error), 'NSError')['reason'])
            continue
        for flip in (0, 1):
            # Swap sampler bindings to test each texture with both filters.
            result = send(device, 'newBufferWithLength:options:', size, 0)
            addr = send(result, 'contents')
            vm.uc.mem_write(addr, b'\xff' * size)
            cmd = send(queue, 'commandBuffer')
            compute = send(cmd, 'computeCommandEncoder')
            send(compute, 'setComputePipelineState:', kernel)
            send(compute, 'setBuffer:offset:atIndex:', result, 0, 0)
            for slot, texture in enumerate(textures[: max(slots) + 1]):
                send(compute, 'setTexture:atIndex:', texture, slot)
            for slot in range(sampler_count):
                send(compute, 'setSamplerState:atIndex:', samplers[slot ^ flip], slot)
            send(compute, 'dispatchThreadgroups:threadsPerThreadgroup:', groups, threads)
            send(compute, 'endEncoding')
            send(cmd, 'commit')
            send(cmd, 'waitUntilCompleted')
            require(send(cmd, 'status') == 4, 'incomplete command buffer')
            pixels = vm.uc.mem_read(addr, size)
            for i, actual in enumerate(struct.iter_unpack('<4f', pixels)):
                slot = slots[i]
                linear = (i % sampler_count) ^ flip
                weight = 0.5 if linear and i not in fixed_nearest.get(entry, ()) else 1.0
                expected = (slot, weight, (slot + 1) * weight, 1)
                require(actual == expected, f'{entry} flip={flip} lane={i}: {actual} != {expected}')
        print(entry, 'PASS', 2 * len(slots), 'float4 samples')
    if failures:
        raise RuntimeError('\n'.join(failures))
    require(vm.encoder.completed_dispatches == 2 * len(cases), 'missing GPU dispatches')


def run(source_path, cases, sampler_count, fixed_nearest=None):
    from runtime import Darwin

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT / 'pebble-lab/build/PebbleProbe.app')
    parser.add_argument('--metallib', type=Path, help=f'Precompiled {source_path.name} library')
    args = parser.parse_args()
    vm = Darwin(args.guest, diagnostic=True, frameworks=True)
    try:
        exercise(vm, args.metallib, source_path, cases, sampler_count, fixed_nearest or {})
    finally:
        vm.close()


if __name__ == '__main__':
    run(
        Path(__file__).with_name('handles.metal'),
        {
            'selected_color': [4, 4, 4, 4, 0, 1, 2, 3],
            'selected_index': [0, 0, 0, 0, 0, 1, 2, 3],
            'selected': [4, 4, 4, 4, 0, 1, 2, 3],
        },
        sampler_count=2,
    )
