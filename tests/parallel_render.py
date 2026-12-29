"""Check Metal parallel render ordering, one clear, and child isolation on Vulkan.

Compile tests/indirect.metal to target/indirect/indirect.metallib first.
The guest bundle only supplies an address space. No guest entry point runs.
"""
import argparse
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
from runtime import Darwin
from image import require


def exercise(vm, data):
    def send(p, selector, *args):
        return vm.dispatch(False, p, vm.objc.sel(selector), *args, *([0] * (6 - len(args))))

    def first(desc):
        return send(send(desc, 'colorAttachments'), 'objectAtIndexedSubscript:', 0)

    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    native = vm.handle(device, 'MTLDevice')
    lib = vm.obj('MTLLibrary', vm.metal.checked(vm.metal.library(native, data, len(data), 0)))
    desc = send(vm.objc.cls('MTLRenderPipelineDescriptor'), 'new')
    for stage, shader in [('Vertex', 'tile'), ('Fragment', 'paint')]:
        function = send(lib, 'newFunctionWithName:', vm.kit.nsstring(shader))
        send(desc, 'set'+stage+'Function:', function)
    color = first(desc)
    send(color, 'setPixelFormat:', 80)
    paint = send(device, 'newRenderPipelineStateWithDescriptor:error:', desc, 0)
    send(color, 'setBlendingEnabled:', 1)
    send(color, 'setSourceRGBBlendFactor:', 0)
    send(color, 'setSourceAlphaBlendFactor:', 0)
    erase = send(device, 'newRenderPipelineStateWithDescriptor:error:', desc, 0)
    require(paint and erase, 'parallel pipeline creation failed')
    layer = vm.obj('CAMetalLayer', dict(device=device, drawableSize=(1920, 1080), pixelFormat=80))
    drawable = send(layer, 'nextDrawable')
    render_pass = send(vm.objc.cls('MTLRenderPassDescriptor'), 'new')
    visibility = send(device, 'newBufferWithBytes:length:options:', vm.bytes(b'\xff'*32), 32, 0)
    send(render_pass, 'setVisibilityResultBuffer:', visibility)
    snapshot = send(render_pass, 'copy')
    send(render_pass, 'setVisibilityResultBuffer:', 0)
    require(send(snapshot, 'visibilityResultBuffer') == visibility and
            not send(render_pass, 'visibilityResultBuffer'), 'visibility buffer snapshot')
    out = first(snapshot)
    send(out, 'setTexture:', send(drawable, 'texture'))
    send(out, 'setLoadAction:', 2)
    send(out, 'setStoreAction:', 4)
    cmd = send(send(device, 'newCommandQueue'), 'commandBuffer')
    parent = send(cmd, 'parallelRenderCommandEncoderWithDescriptor:', snapshot)
    vm.ref(snapshot, -1)
    a = send(parent, 'renderCommandEncoder')
    b = send(parent, 'renderCommandEncoder')
    draw = 'drawPrimitives:vertexStart:vertexCount:instanceCount:baseInstance:'
    # Child A paints the first two pixels. Its scissor excludes pixels three and four.
    # Child B erases pixel two and paints pixel three. Finish B first.
    send(a, 'setScissorRect:', vm.bytes(struct.pack('<4Q', 460, 40, 2, 1)))
    for mode, offset in [(1, 1), (2, 32), (3, 0)]:
        try:
            send(a, 'setVisibilityResultMode:offset:', mode, offset)
        except ValueError:
            continue
        raise AssertionError('accepted invalid visibility query')
    send(b, 'setVisibilityResultMode:offset:', 1, 8)
    send(b, 'setRenderPipelineState:', erase)
    send(b, draw, 3, 0, 3, 1, 1)
    send(b, 'setRenderPipelineState:', paint)
    send(b, draw, 3, 0, 3, 1, 2)
    send(b, 'setVisibilityResultMode:offset:', 2, 16)
    send(b, 'setVisibilityResultMode:offset:', 0, 0)
    send(b, 'endEncoding')
    send(a, 'setVisibilityResultMode:offset:', 2, 0)
    send(a, 'setRenderPipelineState:', paint)
    send(a, draw, 3, 0, 3, 4, 0)
    send(a, 'endEncoding')
    send(parent, 'setColorStoreAction:atIndex:', 1, 0)
    send(parent, 'endEncoding')
    send(cmd, 'presentDrawable:', drawable)
    send(cmd, 'commit')
    send(cmd, 'waitUntilCompleted')
    expected = bytearray(1920*1080*4)
    start = (40*1920+460)*4
    expected[start:start+12] = b'\xff'*4 + bytes(4) + b'\xff'*4
    require(vm.encoder.frame == expected, 'parallel render clear, child order or raster state mismatch')
    require(vm.encoder.completed_draws == 3 and vm.encoder.parallel_passes == 1 and
            vm.encoder.parallel_children == vm.encoder.max_parallel_children == 2, 'parallel counters')
    counters = struct.unpack('<4Q', vm.uc.mem_read(send(visibility, 'contents'), 32))
    require(counters[0] == 2 and 0 < counters[1] < 2**64-1 and counters[2:] == (0, 2**64-1),
            f'visibility counts, empty segment or untouched guard mismatch {counters}')
    print('PASS one pass, two interleaved children, three draws, 2073600 BGRA pixels, three occlusion queries')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT/'pebble-lab/build/PebbleProbe.app')
    parser.add_argument('--library', type=Path, default=ROOT/'target/indirect/indirect.metallib')
    parser.add_argument('--backend', type=Path, default=ROOT/'target/release/reverse_molten.dll')
    parser.add_argument('--gpu', default='')
    options = parser.parse_args()
    vm = Darwin(options.guest, frameworks=True, backend=options.backend, gpu=options.gpu)
    try:
        exercise(vm, options.library.read_bytes())
    finally:
        vm.close()
