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


def explicit_resources(vm, send, device, texture, sampler, output):
    # The encoded words are GPU addresses and descriptor IDs, never host pointers.
    def make(kind, index, count=1):
        desc = send(vm.objc.cls('MTLArgumentDescriptor'), 'new')
        send(desc, 'setDataType:', kind)
        send(desc, 'setIndex:', index)
        send(desc, 'setArrayLength:', count)
        return desc

    ptrs, tex, sample = make(60, 0, 2), make(58, 2), make(59, 3)
    copy = send(tex, 'copy')
    send(tex, 'setIndex:', 9)
    require(send(copy, 'index') == 2, 'descriptor copy was not independent')
    array = vm.obj('NSArray', [copy, ptrs, sample])
    enc = send(device, 'newArgumentEncoderWithArguments:', array)
    require(send(enc, 'encodedLength') == 32 and send(enc, 'alignment') == 8, 'resource array layout')
    target = send(device, 'newBufferWithLength:options:', 256, 0)
    address = send(target, 'contents')
    vm.uc.mem_write(address, b'Z'*256)
    send(enc, 'setArgumentBuffer:startOffset:arrayElement:', target, 32, 1)
    pointers = vm.bytes(struct.pack('<2Q', output, output))
    offsets = vm.bytes(struct.pack('<2Q', 4, 128))
    send(enc, 'setBuffers:offsets:withRange:', pointers, offsets, 0, 2)
    send(enc, 'setTexture:atIndex:', texture, 2)
    send(enc, 'setSamplerState:atIndex:', sampler, 3)
    base = send(output, 'gpuAddress')
    tid = send(texture, 'gpuResourceID')
    sid = send(sampler, 'gpuResourceID')
    require(base and tid and sid, 'empty resource word')
    words = struct.pack('<4Q', base+4, base+128, tid, sid)
    expected = b'Z'*64 + words + b'Z'*160
    require(vm.uc.mem_read(address, 256) == expected, 'incorrect encoded resources')
    for op, args in [('setBuffers:offsets:withRange:', (pointers, offsets, 1, 2)),
                     ('setBuffer:offset:atIndex:', (output, 512, 0)),
                     ('setTexture:atIndex:', (texture, 0)), ('setBuffer:offset:atIndex:', (0, 16, 0))]:
        try:
            send(enc, op, *args)
        except ValueError:
            pass
        else:
            raise AssertionError('accepted invalid resource write')
    require(vm.uc.mem_read(address, 256) == expected, 'rejected update changed resource table')
    send(enc, 'setBuffer:offset:atIndex:', 0, 0, 0)
    require(vm.uc.mem_read(address+64, 8) == bytes(8), 'null resource did not clear')
    print('PASS explicit buffers, offsets, texture ID, sampler ID and atomic rejection')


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
    desc = send(vm.objc.cls('MTLIntersectionFunctionDescriptor'), 'functionDescriptor')
    send(desc, 'setName:', vm.kit.nsstring('sample_table'))
    fn = checked(send(lib, 'newFunctionWithDescriptor:error:', desc, error))
    table = send(fn, 'newArgumentEncoderWithBufferIndex:', 1)
    length = send(table, 'encodedLength')
    alignment = send(table, 'alignment')
    require(length == 16 and 0 < alignment <= 16 and send(table, 'device') == dev, 'sampler layout')
    compute = send(vm.objc.cls('MTLComputePipelineDescriptor'), 'new')
    slots = send(compute, 'buffers')
    slot = send(slots, 'objectAtIndexedSubscript:', 0)
    send(slot, 'setMutability:', 1)
    send(compute, 'setMaxCallStackDepth:', 1)
    require(send(slot, 'mutability') == 1, 'pipeline buffer hint')
    send(compute, 'reset')
    require(send(slot, 'mutability') == 0, 'reset of buffer descriptor')
    send(compute, 'setComputeFunction:', fn)
    kernel = checked(send(dev, 'newComputePipelineStateWithDescriptor:options:reflection:error:',
                          compute, 0, 0, error))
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
    explicit_resources(vm, send, dev, tex, samplers[0], output)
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
        require(send(cmd, 'status') == 4 and not send(cmd, 'error'), 'compute submission')
        for lane, value in enumerate(struct.iter_unpack('<4f', vm.uc.mem_read(addr, 512))):
            require(value == colors[flip ^ (lane & 1)], f'flip={flip} lane={lane} got {value}')
    words = send(dev, 'newBufferWithLength:options:', 256, 0)
    raw = send(words, 'contents')
    vm.uc.mem_write(raw, struct.pack('<32I', *range(100,132)))
    desc = send(vm.objc.cls('MTLArgumentDescriptor'), 'argumentDescriptor')
    send(desc, 'setDataType:', 60)
    send(desc, 'setArrayLength:', 2)
    table = send(dev, 'newArgumentEncoderWithArguments:', vm.obj('NSArray', [desc]))
    buf = send(dev, 'newBufferWithLength:options:', 256, 0)
    send(table, 'setArgumentBuffer:offset:', buf, 0)
    send(table, 'setBuffer:offset:atIndex:', words, 0, 0)
    send(table, 'setBuffer:offset:atIndex:', words, 128, 1)
    fn = send(lib, 'newFunctionWithName:', vm.kit.nsstring('pointer_table'))
    kernel = checked(send(dev, 'newComputePipelineStateWithFunction:error:', fn, error))
    cmd = send(queue, 'commandBuffer')
    enc = send(cmd, 'computeCommandEncoder')
    send(enc, 'setComputePipelineState:', kernel)
    send(enc, 'setBuffer:offset:atIndex:', buf, 0, 0)
    send(enc, 'useResource:usage:', words, 3)
    send(enc, 'dispatchThreadgroups:threadsPerThreadgroup:', groups, threads)
    send(enc, 'endEncoding')
    send(cmd, 'commit')
    send(cmd, 'waitUntilCompleted')
    expected = [(100+i)*17+i for i in range(32)]
    require(list(struct.unpack('<32I', vm.uc.mem_read(raw+128,128))) == expected, 'indirect device addresses')
    require(vm.encoder.completed_dispatches == 3, 'missing GPU work')
    print('PASS GPU read and write using two encoded device pointers')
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
