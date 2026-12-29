"""Read a loaded depth attachment from a fragment shader during depth testing."""
import argparse
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'pebble-lab/darwin'))
from runtime import Darwin
from image import require
from msl import compile_library
from unicorn.arm64_const import UC_ARM64_REG_D0 as D0


def exercise(vm):
    def send(p, op, *args):
        return vm.dispatch(False, p, vm.objc.sel(op), *args, *([0] * (6 - len(args))))

    def new(kind):
        return send(vm.objc.cls(kind), 'new')

    device = vm.service('MTLCreateSystemDefaultDevice', *([0]*8))
    native = vm.handle(device, 'MTLDevice')
    error = vm.alloc(8)
    lib = compile_library(vm, native, Path(__file__).with_suffix('.metal').read_bytes(),
                          {'languageVersion': 0x20003}, error)
    if not lib:
        raise RuntimeError(vm.handle(vm.abi.get(error), 'NSError')['reason'])
    desc = new('MTLRenderPipelineDescriptor')
    for stage, shader in [('Vertex', 'depth_quad'), ('Fragment', 'sample_depth')]:
        send(desc, 'set'+stage+'Function:', send(lib, 'newFunctionWithName:', vm.kit.nsstring(shader)))
    for target in ('Depth', 'Stencil'):
        send(desc, 'set'+target+'AttachmentPixelFormat:', 260)
    send(send(send(desc, 'colorAttachments'), 'objectAtIndexedSubscript:', 0), 'setPixelFormat:', 80)
    pipeline = send(device, 'newRenderPipelineStateWithDescriptor:error:', desc, error)
    require(pipeline, f'depth pipeline failed {vm.pipeline_failures}')
    tests = new('MTLDepthStencilDescriptor')
    send(tests, 'setDepthCompareFunction:', 1)
    read_only = send(device, 'newDepthStencilStateWithDescriptor:', tests)
    size = 64
    td = vm.obj('MTLTextureDescriptor', dict(pixelFormat=260, width=size, height=size, usage=21,
                                            storageMode=2, mipmapLevelCount=1, textureType=2))
    target = send(device, 'newTextureWithDescriptor:', td)
    queue = send(device, 'newCommandQueue')
    layer = vm.obj('CAMetalLayer', dict(device=device, drawableSize=(size, size), pixelFormat=80))
    for clear, expected in [(0.75, b'\xff\x00\xbf\xff'), (0.25, bytes(4))]:
        drawable = send(layer, 'nextDrawable')
        render_pass = new('MTLRenderPassDescriptor')
        z = send(render_pass, 'depthAttachment')
        stencil = send(render_pass, 'stencilAttachment')
        for a in (z, stencil):
            send(a, 'setTexture:', target)
            send(a, 'setLoadAction:', 2)
            send(a, 'setStoreAction:', 1)
        vm.uc.reg_write(D0, struct.unpack('<Q', struct.pack('<d', clear))[0])
        send(z, 'setClearDepth:')
        cmd = send(queue, 'commandBuffer')
        # Produce depth on the GPU in the same command buffer as the reader.
        send(send(cmd, 'renderCommandEncoderWithDescriptor:', render_pass), 'endEncoding')
        for a in (z, stencil):
            send(a, 'setLoadAction:', 1)
        out = send(send(render_pass, 'colorAttachments'), 'objectAtIndexedSubscript:', 0)
        send(out, 'setTexture:', send(drawable, 'texture'))
        send(out, 'setLoadAction:', 2)
        send(out, 'setStoreAction:', 1)
        before = vm.metal_abi.texture_bytes
        enc = send(cmd, 'renderCommandEncoderWithDescriptor:', render_pass)
        send(enc, 'setRenderPipelineState:', pipeline)
        send(enc, 'setDepthStencilState:', read_only)
        send(enc, 'setFragmentTexture:atIndex:', target, 0)
        send(enc, 'drawPrimitives:vertexStart:vertexCount:', 3, 0, 3)
        send(enc, 'endEncoding')
        send(cmd, 'presentDrawable:', drawable)
        send(cmd, 'commit')
        send(cmd, 'waitUntilCompleted')
        require(vm.encoder.frame == expected*(size*size), f'depth mismatch {vm.encoder.frame[:4]}')
        require(vm.metal_abi.texture_bytes == before, 'unreleased depth copy')
    require(vm.encoder.depth_snapshots == 2, 'unexpected snapshot count')
    print('PASS depth sampled and tested in one pass, 8192 BGRA pixels, transient images retired')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT/'pebble-lab/build/PebbleProbe.app')
    parser.add_argument('--backend', type=Path)
    parser.add_argument('--gpu')
    opts = parser.parse_args()
    vm = Darwin(opts.guest, diagnostic=True, frameworks=True, backend=opts.backend, gpu=opts.gpu)
    try:
        exercise(vm)
    finally:
        vm.close()
