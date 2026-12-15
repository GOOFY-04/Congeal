"""Exercise Metal texture view selectors and lifetime on a Windows GPU."""
import argparse
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from image import require
from runtime import Darwin, SP
from metal_abi import COPY_IMAGE, DOWNLOAD


def exercise(vm):
    def send(p, op, *args):
        return vm.dispatch(False, p, vm.objc.sel(op), *args, *([0] * (6 - len(args))))

    view = 'newTextureViewWithPixelFormat:textureType:levels:slices:'
    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    abi = vm.metal_abi
    desc = vm.obj('MTLTextureDescriptor', dict(pixelFormat=125, width=16, height=8,
                  mipmapLevelCount=4, arrayLength=3, textureType=3, usage=7, storageMode=0))
    before = abi.texture_bytes
    root = send(device, 'newTextureWithDescriptor:', desc)
    charged = abi.texture_bytes
    sub = send(root, view, 125, 3, 1, 3, 1, 2)
    leaf = send(sub, view, 125, 2, 1, 1, 1, 1)
    full = send(leaf, 'newTextureViewWithPixelFormat:', 125)
    require(send(root, 'parentTexture') == 0, 'root has a parent')
    require(send(leaf, 'parentTexture') == sub and send(sub, 'parentTexture') == root, 'wrong parent')
    require(send(leaf, 'parentRelativeLevel') == send(leaf, 'parentRelativeSlice') == 1, 'wrong offsets')
    require(send(sub, 'arrayLength') == 2 and send(sub, 'mipmapLevelCount') == 3, 'array shape')
    require((send(full, 'width'), send(full, 'height')) == (4, 2), 'wrong extent')
    require(charged > before and abi.texture_bytes == charged, 'double-counted allocation')
    for args in [(125, 2, 1, 0, 0, 1), (125, 2, 1, 1, 0, 2), (125, 3, 1, 1, 2, 2),
                 (125, 2, 1 << 32, 1, 1, 1), (125, 2, 1, 1, 1 << 32, 1),
                 (125, 2, 1, 1, 0, 0), (125, 5, 0, 1, 0, 1)]:
        try:
            send(root, view, *args)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid range succeeded')
    for level, layer in [(0xffffffff, 0), (0, 0xffffffff)]:
        require(not abi.lib.rm_texture_view(abi.textures[root], 125, 2, level, 1, layer, 1),
                'C ABI accepted range overflow')
        require(b'overflow' in vm.metal.last_error(), 'wrong overflow reason')
    region = (0, 0, 0, 4, 2, 1)
    data = struct.pack('<32f', *range(32))
    abi._region(full, region, 0, vm.bytes(data), 64, True)
    require(abi._region(root, region, 2, 0, 64, False, 2) == data, 'nested view write did not alias')
    reversed_data = struct.pack('<32f', *reversed(range(32)))
    abi._region(root, region, 2, vm.bytes(reversed_data), 64, True, 2)
    for p in (root, sub, leaf):
        vm.ref(p, -1)
    require(abi.texture_bytes == charged and send(leaf, 'parentTexture') == sub, 'premature parent release')
    require(abi.readback(full) == reversed_data, 'view read after parent release')
    vm.ref(full, -1)
    require(abi.texture_bytes == before and all(p not in abi.textures for p in (root, sub, leaf, full)),
            'texture reference leak')
    print('PASS nested RGBA32Float view dispatch, range validation, aliasing and parent lifetime')

    # Hold more than 1024 distinct view handles over a single allocation,
    # then free one, reuse capacity and verify the last view retains its root.
    initial_count = len(abi.textures)
    original_limit = abi.texture_handle_limit
    prior_live = abi.live_texture_views
    require(original_limit == 1024, 'unexpected default texture object budget')
    root = send(device, 'newTextureWithDescriptor:', desc)
    held = [send(root, view, 125, 2, 2, 1, 2, 1) for _ in range(1024 - len(abi.textures))]
    try:
        send(root, view, 125, 2, 2, 1, 2, 1)
    except ValueError as exc:
        require(str(exc) == 'lab texture handle limit', 'wrong texture refusal')
    else:
        raise AssertionError('texture handle cap ignored')
    abi.texture_handle_limit = 2048
    byte_limit = abi.texture_limit
    abi.texture_limit = charged
    try:
        send(device, 'newTextureWithDescriptor:', desc)
    except ValueError as exc:
        require(str(exc) == 'lab texture byte limit', 'unexpected backing allocation error')
    else:
        raise AssertionError('relaxed handle cap also relaxed the texture byte limit')
    held += [send(root, view, 125, 2, 2, 1, 2, 1) for _ in range(64)]
    abi.texture_limit = byte_limit
    require(len(abi.textures) == 1088 and abi.live_texture_views == prior_live + len(held) and
            abi.peak_texture_views >= len(held) and abi.texture_bytes == charged, 'view accounting')
    require(len({abi.textures[p] for p in held}) == len(held), 'duplicate view handles')
    abi.texture_handle_limit = len(abi.textures)
    vm.ref(held.pop(), -1)
    held.append(send(root, view, 125, 2, 2, 1, 2, 1))
    vm.ref(root, -1)
    abi._region(held[0], region, 0, vm.bytes(data), 64, True)
    require(abi.readback(held[-1]) == data, 'view storage changed when exceeding 1024 handles')
    for ptr in held:
        vm.ref(ptr, -1)
    abi.texture_handle_limit = original_limit
    require(len(abi.textures) == initial_count and abi.live_texture_views == prior_live
            and abi.texture_bytes == before and root not in abi.textures, 'live view leak')
    print('PASS bounded texture handle expansion, aliasing, release and slot reuse')

    # Dispatch a write and read through the resource-array barrier in a single encoder.
    source = (ROOT / 'tests/dual_views.metal').read_bytes()
    lib = vm.obj('MTLLibrary', vm.metal.checked(vm.metal.library(
        vm.handle(device, 'MTLDevice'), source, len(source), 1)))

    def kernel(name):
        fn = send(lib, 'newFunctionWithName:', vm.kit.nsstring(name))
        return send(device, 'newComputePipelineStateWithFunction:error:', fn, 0)

    t = send(device, 'newTextureWithDescriptor:', desc)
    plane = send(t, view, 125, 2, 2, 1, 2, 1)
    buf = send(device, 'newBufferWithLength:options:', 1024, 0)
    cmd = send(send(device, 'newCommandQueue'), 'commandBuffer')
    enc = send(cmd, 'computeCommandEncoder')
    groups, threads = [vm.bytes(struct.pack('<3Q', x, x, 1)) for x in (2, 1)]
    send(enc, 'setComputePipelineState:', kernel('paint_view'))
    send(enc, 'setTexture:atIndex:', plane, 0)
    send(enc, 'dispatchThreadgroups:threadsPerThreadgroup:', groups, threads)
    barrier = 'memoryBarrierWithResources:count:'
    for address, count in [(0, 1), (vm.bytes(struct.pack('<Q', device)), 1), (threads, 4097)]:
        try:
            send(enc, barrier, address, count)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid compute barrier accepted')
    send(enc, barrier, vm.bytes(struct.pack('<2Q', plane, buf)), 2)
    send(enc, 'setComputePipelineState:', kernel('read_view'))
    send(enc, 'setBuffer:offset:atIndex:', buf, 0, 0)
    send(enc, 'dispatchThreadgroups:threadsPerThreadgroup:', groups, threads)
    send(enc, 'endEncoding')
    # A 2x2 rectangle from mip 2, slice 2 is copied into a second array,
    # then downloaded with a padded row stride and a nonzero buffer offset.
    dest = send(device, 'newTextureWithDescriptor:', desc)
    blit = send(cmd, 'blitCommandEncoder')
    origin = vm.bytes(bytes(24))
    size = vm.bytes(struct.pack('<3Q', 2, 2, 1))
    old_sp = vm.uc.reg_read(SP)
    try:
        vm.uc.reg_write(SP, vm.bytes(struct.pack('<3Q', 1, 1, origin)))
        send(blit, COPY_IMAGE, t, 2, 2, origin, size, dest)
        vm.uc.reg_write(SP, vm.bytes(struct.pack('<3Q', 256, 256, 0)))
        send(blit, DOWNLOAD, dest, 1, 1, origin, size, buf)
    finally:
        vm.uc.reg_write(SP, old_sp)
    send(blit, 'endEncoding')
    vm.ref(plane, -1)
    vm.ref(t, -1)
    vm.ref(dest, -1)
    send(cmd, 'commit')
    send(cmd, 'waitUntilCompleted')
    require(send(cmd, 'status') == 4, 'GPU submission failed')
    expected = b''.join(struct.pack('<4f', i + 1, i % 2, i // 2, 1) for i in range(4))
    raw = abi.blit_buffer(buf, 0, 1024)
    require(raw[:64] == expected, 'barrier readback')
    require(raw[256:288] + raw[512:544] == expected, 'image blit readback')
    vm.ref(buf, -1)
    require(abi.texture_bytes == before, 'texture leaked after submission')
    print('PASS GPU resource barrier, image copy and padded texture download')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT / 'pebble-lab/build/PebbleProbe.app')
    machine = Darwin(parser.parse_args().guest, diagnostic=True, frameworks=True)
    try:
        exercise(machine)
    finally:
        machine.close()
