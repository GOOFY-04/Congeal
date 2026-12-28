"""Verify BC1 and BC3 mip copies by sampling their colors on the GPU."""
import argparse
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from image import require  # noqa: E402
from runtime import Darwin, SP  # noqa: E402
from metal_abi import COPY_IMAGE  # noqa: E402


def exercise(vm):
    def send(p, selector, *args):
        return vm.dispatch(False, p, vm.objc.sel(selector), *args, *([0] * (6 - len(args))))

    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    require(send(device, 'supportsBCTextureCompression') and send(device, 'isBCTextureCompressionSupported'),
            'a BC-capable GPU and current backend are required')
    native = vm.handle(device, 'MTLDevice')
    source = Path(__file__).with_suffix('.metal').read_bytes()
    lib = vm.obj('MTLLibrary', vm.metal.checked(vm.metal.library(native, source, len(source), 1)))
    fn = send(lib, 'newFunctionWithName:', vm.kit.nsstring('read_tail'))
    kernel = send(device, 'newComputePipelineStateWithFunction:error:', fn, 0)
    require(kernel, 'BC pipeline')
    queue = send(device, 'newCommandQueue')
    origin = vm.bytes(bytes(24))
    for fmt in (130, 134):
        def texture(storage):
            td = vm.obj('MTLTextureDescriptor', dict(pixelFormat=fmt, width=16, height=8,
                        mipmapLevelCount=5, arrayLength=1, textureType=2, usage=1, storageMode=storage))
            return send(device, 'newTextureWithDescriptor:', td)

        src, dst = texture(1), texture(2)
        output = send(device, 'newBufferWithLength:options:', 80, 0)
        cmd = send(queue, 'commandBuffer')
        blit = send(cmd, 'blitCommandEncoder')
        expected = []
        for i, color in enumerate((0xf800, 0x07e0, 0x001f, 0xffe0, 0xf81f)):
            width, height = 16 >> i, max(1, 8 >> i)
            rgb = [float(bool(color & mask)) for mask in (0xf800, 0x07e0, 0x001f)]
            alpha = int(fmt == 130 or i % 2 == 0)
            expected.append((*rgb, float(alpha)))
            block = struct.pack('<HHI', color, 0, 0)
            if fmt == 134:
                block = bytes([255 * alpha]) + bytes(7) + block
            data = block * ((width+3)//4) * ((height+3)//4)
            region = vm.bytes(struct.pack('<6Q', 0, 0, 0, width, height, 1))
            pitch = ((width+3)//4)*len(block)
            send(src, 'replaceRegion:mipmapLevel:withBytes:bytesPerRow:', region, i, vm.bytes(data), pitch)
            old = vm.uc.reg_read(SP)
            try:
                vm.uc.reg_write(SP, vm.bytes(struct.pack('<3Q', 0, i, origin)))
                # Only the final padded block may extend to the common physical edge.
                if i == 4:
                    for w, h in ((8, 4), (3, 4), (4, 5)):
                        try:
                            send(blit, COPY_IMAGE, src, 0, i, origin, vm.bytes(struct.pack('<3Q', w, h, 1)), dst)
                        except ValueError:
                            continue
                        raise AssertionError('accepted excess BC block or partial texel extent')
                size = vm.bytes(struct.pack('<3Q', max(4, width), max(4, height), 1))
                send(blit, COPY_IMAGE, src, 0, i, origin, size, dst)
            finally:
                vm.uc.reg_write(SP, old)
        send(blit, 'endEncoding')
        enc = send(cmd, 'computeCommandEncoder')
        send(enc, 'setComputePipelineState:', kernel)
        send(enc, 'setBuffer:offset:atIndex:', output, 0, 0)
        send(enc, 'setTexture:atIndex:', dst, 0)
        groups, threads = [vm.bytes(struct.pack('<3Q', n, 1, 1)) for n in (1, 5)]
        send(enc, 'dispatchThreadgroups:threadsPerThreadgroup:', groups, threads)
        send(enc, 'endEncoding')
        send(cmd, 'commit')
        send(cmd, 'waitUntilCompleted')
        require(send(cmd, 'status') == 4, 'incomplete GPU submission')
        raw = vm.uc.mem_read(send(output, 'contents'), 80)
        actual = list(struct.iter_unpack('<4f', raw))
        require(actual == expected, f'format {fmt} colors {actual}')
    require(vm.metal_abi.bc_textures == {130: 2, 134: 2} and vm.metal_abi.bc_padded_blits == 6,
            'unexpected compressed texture or padded-copy counts')
    print('PASS BC1 and BC3, five distinct mip colors including 1x1, alpha, padding and invalid extents')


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
