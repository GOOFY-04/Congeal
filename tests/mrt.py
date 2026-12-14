"""Read back two Metal color attachments after each GPU draw through Objective-C."""

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from image import require
from msl import compile_library
from runtime import Darwin
from metal_abi import Record


def exercise(vm):
    def send(p, selector, *args):
        return vm.dispatch(False, p, vm.objc.sel(selector), *args, *([0] * (6 - len(args))))

    def attachment(desc, index):
        return send(send(desc, 'colorAttachments'), 'objectAtIndexedSubscript:', index)

    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    native = vm.handle(device, 'MTLDevice')
    print(vm.metal.name(native).decode())
    error = vm.alloc(8)
    source = Path(__file__).with_suffix('.metal').read_bytes()
    lib = compile_library(vm, native, source, {'languageVersion': 0x20003}, error)
    if not lib:
        raise RuntimeError(vm.handle(vm.abi.get(error), 'NSError')['reason'])
    desc = send(vm.objc.cls('MTLRenderPipelineDescriptor'), 'new')
    for stage in ('Vertex', 'Fragment'):
        fn = send(lib, 'newFunctionWithName:', vm.kit.nsstring('mrt_' + stage.lower()))
        send(desc, f'set{stage}Function:', fn)

    # Odd width also exercises row padding in the independent host blit.
    width, height, rgba8 = 65, 37, 70
    tex_desc = send(vm.objc.cls('MTLTextureDescriptor'),
                    'texture2DDescriptorWithPixelFormat:width:height:mipmapped:',
                    rgba8, width, height, 0)
    send(tex_desc, 'setUsage:', 4)
    render_pass = send(vm.objc.cls('MTLRenderPassDescriptor'), 'new')
    targets = []
    for i in range(2):
        send(attachment(desc, i), 'setPixelFormat:', rgba8)
        texture = send(device, 'newTextureWithDescriptor:', tex_desc)
        targets.append(texture)
        color = attachment(render_pass, i)
        send(color, 'setTexture:', texture)
        send(color, 'setLoadAction:', 2)  # Clear to transparent black.
        send(color, 'setStoreAction:', 1)

    # Change the descriptor before using the first pipeline. Each pipeline
    # must retain its own per-target masks. Metal uses R=8, G=4, B=2, A=1.
    cases = []
    for masks, expected in (
        ((15, 15), (b'\xff\xff\x00\xff', b'\x00\xff\xff\xff')),
        ((8, 2), (b'\xff\x00\x00\x00', b'\x00\x00\xff\x00')),
    ):
        for i, mask in enumerate(masks):
            send(attachment(desc, i), 'setWriteMask:', mask)
        state = send(device, 'newRenderPipelineStateWithDescriptor:error:', desc, error)
        require(state, f'MRT pipeline rejected {vm.pipeline_failures}')
        cases.append((state, masks, expected))

    queue = send(device, 'newCommandQueue')
    for state, masks, expected in cases:
        cmd = send(queue, 'commandBuffer')
        enc = send(cmd, 'renderCommandEncoderWithDescriptor:', render_pass)
        send(enc, 'setRenderPipelineState:', state)
        send(enc, 'drawPrimitives:vertexStart:vertexCount:', 3, 0, 3)
        send(enc, 'endEncoding')
        send(cmd, 'commit')
        send(cmd, 'waitUntilCompleted')
        require(send(cmd, 'status') == 4, 'MRT command buffer incomplete')
        for i, texture in enumerate(targets):
            raw = vm.metal_abi.blit_readback(texture)
            require(raw == expected[i] * (width * height),
                    f'MRT slot {i} masks {masks} expected {expected[i].hex()}, first pixel {raw[:4].hex()}')
        print('PASS MRT masks', masks, '2 x', width * height, 'RGBA8 pixels')
    require(vm.encoder.completed_draws == len(cases), 'missing MRT draws')

    # Slot 7 alone, with slots 0..6 unused. Clear the cyan target and then
    # detach it before submission to check the encoded pass's lifetime.
    sparse = send(vm.objc.cls('MTLRenderPassDescriptor'), 'new')
    last = attachment(sparse, 7)
    send(last, 'setTexture:', targets[1])
    send(last, 'setLoadAction:', 2)
    send(last, 'setStoreAction:', 1)
    cmd = send(queue, 'commandBuffer')
    enc = send(cmd, 'renderCommandEncoderWithDescriptor:', sparse)
    send(last, 'setTexture:', 0)
    send(enc, 'endEncoding')
    send(cmd, 'commit')
    send(cmd, 'waitUntilCompleted')
    require(vm.metal_abi.blit_readback(targets[1]) == bytes(width * height * 4), 'slot 7 clear')
    require(vm.metal_abi.blit_readback(targets[0]) == expected[0] * (width * height), 'slot 0 overwritten')
    print('PASS sparse color slot 7, attachment detached after encoding')

    # Raw C ABI rejects malformed continuation records before any GPU work.
    api = vm.metal_abi.lib
    q = vm.metal.checked(api.rm_object(native, 1, 64))
    try:
        def reject(reason, *records):
            buf = (Record * len(records))(*records)
            cb = api.rm_record(q, buf, len(buf))
            if cb:
                vm.metal.destroy(cb)
                raise AssertionError('invalid color records accepted')
            require(reason in vm.metal.last_error().decode(), 'unexpected color rejection')

        texture = vm.metal_abi.textures[targets[0]]
        extra = Record(op=47, slot=1, a=texture)
        reject('missing Render', extra)
        reject('expected Render', extra, Record(op=2))
        reject('duplicate color slot', extra, extra, Record(op=3))
        for slot in (0, 8):
            reject('invalid extra color attachment', Record(op=47, slot=slot, a=texture))
        print('PASS orphan, interrupted, duplicate and out-of-bounds color records')
    finally:
        vm.metal.destroy(q)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT / 'pebble-lab/build/PebbleProbe.app')
    vm = Darwin(parser.parse_args().guest, diagnostic=True, frameworks=True)
    try:
        exercise(vm)
    finally:
        vm.close()
