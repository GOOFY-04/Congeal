"""Run a Metal argument-buffer sampler array against a texture slot on Vulkan."""

import argparse
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from image import require  # noqa: E402
from msl import compile_library  # noqa: E402
from runtime import Darwin  # noqa: E402


def exercise(vm):
    def send(p, selector, *args):
        return vm.dispatch(False, p, vm.objc.sel(selector), *args, *([0] * (6 - len(args))))

    dev = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    native = vm.handle(dev, 'MTLDevice')
    error = vm.alloc(8)

    def checked(obj):
        if not obj:
            raise RuntimeError(vm.handle(vm.abi.get(error), 'NSError')['reason'])
        return obj

    source = Path(__file__).with_suffix('.metal').read_bytes()
    lib = checked(compile_library(vm, native, source, {'languageVersion': 0x20003}, error))
    fn = send(lib, 'newFunctionWithName:', vm.kit.nsstring('sample_table'))
    table = send(fn, 'newArgumentEncoderWithBufferIndex:', 1)
    length = send(table, 'encodedLength')
    alignment = send(table, 'alignment')
    require(length == 16 and 0 < alignment <= 16 and send(table, 'device') == dev, 'sampler layout')
    kernel = checked(send(dev, 'newComputePipelineStateWithFunction:error:', fn, error))
    desc = send(vm.objc.cls('MTLTextureDescriptor'),
                'texture2DDescriptorWithPixelFormat:width:height:mipmapped:', 115, 2, 1, 0)
    tex = send(dev, 'newTextureWithDescriptor:', desc)
    region = vm.bytes(struct.pack('<6Q', 0, 0, 0, 2, 1, 1))
    pixels = vm.bytes(struct.pack('<8e', 0, 1, 0, 1, 1, 0, 1, 1))
    send(tex, 'replaceRegion:mipmapLevel:withBytes:bytesPerRow:', region, 0, pixels, 16)
    samplers = []
    for linear in (0, 1):
        sd = send(vm.objc.cls('MTLSamplerDescriptor'), 'new')
        send(sd, 'setSupportArgumentBuffers:', 1)
        send(sd, 'setMinFilter:', linear)
        send(sd, 'setMagFilter:', linear)
        samplers.append(send(dev, 'newSamplerStateWithDescriptor:', sd))
    ids = [send(obj, 'gpuResourceID') for obj in samplers]
    require(0 not in ids and ids[0] != ids[1], 'sampler identities')
    queue = send(dev, 'newCommandQueue')
    groups, threads = [vm.bytes(struct.pack('<3Q', x, 1, 1)) for x in (1, 32)]
    output = send(dev, 'newBufferWithLength:options:', 512, 0)
    addr = send(output, 'contents')
    colors = [(1, 0, 1, 1), (0.5, 0.5, 0.5, 1)]
    pointers = vm.bytes(struct.pack('<2Q', *samplers))
    for flip in (0, 1):
        buffer = send(dev, 'newBufferWithLength:options:', 512, flip << 4)
        base = send(buffer, 'contents')
        vm.uc.mem_write(base, b'Z' * 512)
        if flip:
            send(table, 'setArgumentBuffer:startOffset:arrayElement:', buffer, 240, 1)
            for i in (0, 1):
                send(table, 'setSamplerState:atIndex:', samplers[1-i], 3+i)
        else:
            send(table, 'setArgumentBuffer:offset:', buffer, 256)
            send(table, 'setSamplerStates:withRange:', pointers, 3, 2)
        expected = b'Z' * 256 + struct.pack('<2Q', ids[flip], ids[1-flip]) + b'Z' * 240
        require(vm.uc.mem_read(base, 512) == expected, 'wrong ID or padding write')
        for op, args in [('setArgumentBuffer:offset:', (buffer, 512)),
                         ('setSamplerState:atIndex:', (samplers[0], 2)),
                         ('setSamplerStates:withRange:', (pointers, 4, 2))]:
            try:
                send(table, op, *args)
            except ValueError:
                pass
            else:
                raise AssertionError('accepted invalid range ' + op)
        require(vm.uc.mem_read(base, 512) == expected, 'partial writes after rejection')
        cmd = send(queue, 'commandBuffer')
        enc = send(cmd, 'computeCommandEncoder')
        send(enc, 'setComputePipelineState:', kernel)
        send(enc, 'setBuffer:offset:atIndex:', output, 0, 0)
        send(enc, 'setBuffer:offset:atIndex:', buffer, 256, 1)
        send(enc, 'setTexture:atIndex:', tex, 2)
        send(enc, 'dispatchThreadgroups:threadsPerThreadgroup:', groups, threads)
        send(enc, 'endEncoding')
        send(cmd, 'commit')
        send(cmd, 'waitUntilCompleted')
        require(send(cmd, 'status') == 4, 'compute submission')
        for lane, value in enumerate(struct.iter_unpack('<4f', vm.uc.mem_read(addr, 512))):
            require(value == colors[flip ^ (lane & 1)], f'flip={flip} lane={lane} got {value}')
    require(vm.encoder.completed_dispatches == 2, 'missing GPU work')
    print('PASS 64 float4 samples, nonuniform sampler array, shared and managed argument buffers')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT / 'pebble-lab/build/PebbleProbe.app')
    parser.add_argument('--backend', type=Path)
    parser.add_argument('--gpu')
    args = parser.parse_args()
    machine = Darwin(args.guest, diagnostic=True, frameworks=True, backend=args.backend, gpu=args.gpu)
    try:
        exercise(machine)
    finally:
        machine.close()
