"""Exercise the Objective-C selector bridge with the same GPU workload as indirect.cpp.

Uses only a guest address space and host-created descriptors. No application
entry point or third-party shaders are used in this independent test.
"""

from pathlib import Path
import argparse
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from runtime import Darwin
from image import require
from metal_abi import layout


def exercise(vm):
    def send(p, selector, *args):
        return vm.dispatch(False, p, vm.objc.sel(selector), *args, *([0] * (6 - len(args))))

    require(layout(152, 7, 9) == (32, 3, 4) and layout(130, 1, 1) == (8, 1, 4), 'BC layout')
    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    native = vm.handle(device, 'MTLDevice')
    data = (ROOT / 'target/indirect/indirect.metallib').read_bytes()
    lib = vm.obj('MTLLibrary', vm.metal.checked(vm.metal.library(native, data, len(data), 0)))

    def shader(name):
        return send(lib, 'newFunctionWithName:', vm.kit.nsstring(name))

    kernel = send(device, 'newComputePipelineStateWithFunction:error:', shader('commands'), 0)
    desc = send(vm.objc.cls('MTLRenderPipelineDescriptor'), 'new')
    send(desc, 'setVertexFunction:', shader('tile'))
    send(desc, 'setFragmentFunction:', shader('paint'))
    color = send(send(desc, 'colorAttachments'), 'objectAtIndexedSubscript:', 0)
    send(color, 'setPixelFormat:', 80)
    pipeline = send(device, 'newRenderPipelineStateWithDescriptor:error:', desc, 0)
    require(kernel and pipeline, 'failed to build indirect pipelines')
    # Vertex-only pass with color + depth/stencil formats still specified.
    send(desc, 'setFragmentFunction:', 0)
    send(desc, 'setDepthAttachmentPixelFormat:', 260)
    send(desc, 'setStencilAttachmentPixelFormat:', 260)
    send(desc, 'setRasterizationEnabled:', 0)
    require(not send(desc, 'isRasterizationEnabled'), 'rasterization descriptor did not change')
    discard = send(device, 'newRenderPipelineStateWithDescriptor:error:', desc, 0)
    require(discard and vm.handle(discard, 'MTLRenderPipelineState')['rasterFlags'] == 1,
            f'failed to build a rasterizer-discard pipeline {vm.pipeline_failures}')
    require(vm.handle(pipeline, 'MTLRenderPipelineState')['rasterFlags'] == 0,
            'descriptor mutated the original pipeline')

    hd = vm.objc.alloc_instance(vm.objc.cls('MTLHeapDescriptor'))
    send(hd, 'init')
    send(hd, 'setSize:', 1 << 20)
    heap = send(device, 'newHeapWithDescriptor:', hd)
    buf = send(heap, 'newBufferWithLength:options:', 64, 32)
    cube_desc = vm.obj(
        'MTLTextureDescriptor',
        dict(
            textureType=5,
            arrayLength=1,
            pixelFormat=70,
            width=16,
            height=16,
            mipmapLevelCount=1,
            usage=1,
            storageMode=2,
        ),
    )
    cube = send(heap, 'newTextureWithDescriptor:', cube_desc)
    require(vm.metal_abi.texture_sizes[cube] == 16 * 16 * 4 * 6, 'cube size')
    vm.ref(cube, -1)
    idx = send(
        device,
        'newBufferWithBytes:length:options:',
        vm.bytes(struct.pack('<6H', 99, 99, 1, 2, 3, 99)),
        12,
        0,
    )
    require(send(buf, 'contents') == 0, 'private memory exposed')
    vm.ref(heap, -1)
    cmd = send(send(device, 'newCommandQueue'), 'commandBuffer')
    staging = send(device, 'newBufferWithLength:options:', 64, 0)
    blit = send(cmd, 'blitCommandEncoder')
    send(blit, 'fillBuffer:range:value:', buf, 0, 64, 0x2A)
    send(blit, 'copyFromBuffer:sourceOffset:toBuffer:destinationOffset:size:', buf, 0, staging, 0, 64)
    send(blit, 'endEncoding')
    compute = send(cmd, 'computeCommandEncoder')
    send(compute, 'setComputePipelineState:', kernel)
    send(compute, 'setBuffer:offset:atIndex:', buf, 0, 0)
    size = vm.bytes(struct.pack('<3Q', 1, 1, 1))
    send(compute, 'dispatchThreadgroups:threadsPerThreadgroup:', size, size)
    send(compute, 'endEncoding')

    layer = vm.obj('CAMetalLayer', dict(device=device, drawableSize=(1920, 1080), pixelFormat=80))
    drawable = send(layer, 'nextDrawable')
    render_pass = send(vm.objc.cls('MTLRenderPassDescriptor'), 'new')
    attachment = send(send(render_pass, 'colorAttachments'), 'objectAtIndexedSubscript:', 0)
    send(attachment, 'setTexture:', send(drawable, 'texture'))
    send(attachment, 'setLoadAction:', 2)
    send(attachment, 'setStoreAction:', 1)
    render = send(cmd, 'renderCommandEncoderWithDescriptor:', render_pass)
    send(render, 'setRenderPipelineState:', pipeline)
    draw = 'drawPrimitives:indirectBuffer:indirectBufferOffset:'
    for bad in (2, 52):
        try:
            send(render, draw, 3, buf, bad)
        except ValueError as exc:
            require(str(exc) == 'invalid indirect arguments', 'unexpected rejection')
        else:
            raise AssertionError('bad indirect offset accepted')
    send(render, draw, 3, buf, 16)
    send(
        render,
        'drawIndexedPrimitives:indexType:indexBuffer:indexBufferOffset:indirectBuffer:indirectBufferOffset:',
        3,
        0,
        idx,
        2,
        buf,
        32,
    )
    send(render, 'endEncoding')
    send(cmd, 'presentDrawable:', drawable)
    send(cmd, 'commit')
    send(cmd, 'waitUntilCompleted')
    require(bytes(vm.uc.mem_read(send(staging, 'contents'), 64)) == bytes([0x2A]) * 64, 'buffer blit')
    require(vm.encoder.completed_dispatches == 1 and vm.encoder.completed_draws == 2, 'missing GPU work')
    row = bytes(460 * 4) + bytes([255]) * (1000 * 4) + bytes(460 * 4)
    border = bytes(40 * 1920 * 4)
    require(vm.encoder.frame == border + row * 1000 + border, 'unexpected BGRA image')
    print(vm.metal.name(native).decode(), 'PASS Metal compute, heap, both indirect draws, 2073600 pixels')
    # Verify Metal's R=8 / G=4 / B=2 / A=1 against BGRA bytes after a zero clear.
    send(desc, 'setRasterizationEnabled:', 1)
    send(desc, 'setDepthAttachmentPixelFormat:', 0)
    send(desc, 'setStencilAttachmentPixelFormat:', 0)
    send(desc, 'setFragmentFunction:', shader('paint'))
    for mask in (0, 8, 4, 2, 1, 13):
        send(color, 'setWriteMask:', mask)
        masked = send(device, 'newRenderPipelineStateWithDescriptor:error:', desc, 0)
        require(masked, f'mask {mask} pipeline rejected {vm.pipeline_failures}')
        dst = send(layer, 'nextDrawable')
        send(attachment, 'setTexture:', send(dst, 'texture'))
        cb = send(send(device, 'newCommandQueue'), 'commandBuffer')
        enc = send(cb, 'renderCommandEncoderWithDescriptor:', render_pass)
        send(enc, 'setRenderPipelineState:', masked)
        send(enc, 'drawPrimitives:vertexStart:vertexCount:', 3, 0, 3)
        send(enc, 'endEncoding')
        send(cb, 'presentDrawable:', dst)
        send(cb, 'commit')
        send(cb, 'waitUntilCompleted')
        pixel = bytes(255 if mask & bit else 0 for bit in (2, 4, 8, 1))
        offset = (40 * 1920 + 460) * 4
        expected = bytearray(1920 * 1080 * 4)
        expected[offset:offset+4] = pixel
        require(vm.encoder.frame == expected, f'BGRA write mask mismatch {mask}')
    print('PASS 6 Metal color write masks, including zero and individual components')
    vm.ref(buf, -1)
    require(heap not in vm.metal_abi.heaps, 'heap outlived last buffer')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT / 'pebble-lab/build/PebbleProbe.app')
    vm = Darwin(parser.parse_args().guest, diagnostic=True, frameworks=True)
    try:
        exercise(vm)
    finally:
        vm.close()
