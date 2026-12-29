"""Verify actual Vulkan heap aliases through guest Metal selectors."""
from pathlib import Path
import argparse
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from image import require
from runtime import Darwin
from metal_abi import UPLOAD, DOWNLOAD
from unicorn.arm64_const import UC_ARM64_REG_X1 as X1, UC_ARM64_REG_SP as SP


def exercise(vm):
    def send(p, op, *args):
        return vm.dispatch(False, p, vm.objc.sel(op), *args, *([0] * (6 - len(args))))

    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    desc = send(vm.objc.cls('MTLHeapDescriptor'), 'new')
    page = vm.metal_abi.page_size
    size = send(device, 'heapBufferSizeAndAlignWithLength:options:', 133, 0)
    align = vm.uc.reg_read(X1)
    require(size == page and align == page, 'shared reservation must cover a whole page')
    send(desc, 'setStorageMode:', 0)
    send(desc, 'setType:', 1)
    send(desc, 'setSize:', page * 3)
    heap = send(device, 'newHeapWithDescriptor:', desc)
    op = 'newBufferWithLength:options:offset:'
    first = send(heap, op, 133, 0, page)
    second = send(heap, op, 133, 0, page)
    third = send(heap, op, page, 0, page * 2)
    require(not send(heap, op, page + 1, 0, page * 2), 'placement beyond heap')
    for options, offset in ((32, 0), (0, 1), (1, 0)):
        try:
            send(heap, op, 128, options, offset)
        except ValueError:
            continue
        raise AssertionError('invalid placement accepted')
    require(send(first, 'length') == 133 and send(first, 'heapOffset') == page, 'placement metadata')
    a, b, c = (send(p, 'contents') for p in (first, second, third))
    require(len({a, b, c}) == 3, 'separate guest mappings')
    vm.uc.mem_write(c, b'next')
    vm.uc.mem_write(a, b'alias')
    require(vm.uc.mem_read(b, 5) == b'alias' and vm.uc.mem_read(c, 4) == b'next', 'alias data')
    vm.ref(heap, -1)
    vm.ref(first, -1)
    require(heap in vm.metal_abi.heaps and vm.uc.mem_read(b, 5) == b'alias', 'heap lifetime')
    vm.ref(second, -1)
    vm.ref(third, -1)
    require(heap not in vm.metal_abi.heaps, 'heap leak')
    send(desc, 'setType:', 0)
    auto = send(device, 'newHeapWithDescriptor:', desc)
    small = [send(auto, 'newBufferWithLength:options:', 5, 0) for _ in range(4)]
    require(all(small[:3]) and not small[3], 'automatic placement exhaustion')
    vm.ref(small[1], -1)
    reuse = send(auto, 'newBufferWithLength:options:', 5, 0)
    require(send(reuse, 'heapOffset') == page, 'reclaim released range')
    for p in (reuse, small[0], small[2], auto):
        vm.ref(p, -1)
    # A real volume must preserve depth across both requirement and
    # placement calls. A 2D estimate would leave the heap too small.
    volume = vm.obj('MTLTextureDescriptor', dict(textureType=7, width=64, height=64, depth=16,
                    mipmapLevelCount=2, pixelFormat=80, usage=1, arrayLength=1, storageMode=2))
    bytes_needed = send(device, 'heapTextureSizeAndAlignWithDescriptor:', volume)
    align = vm.uc.reg_read(X1)
    require(bytes_needed >= 64*64*16*4 and align > 0, 'volume requirements')
    send(desc, 'setStorageMode:', 2)
    send(desc, 'setType:', 1)
    send(desc, 'setSize:', bytes_needed + align)
    private = send(device, 'newHeapWithDescriptor:', desc)
    placed = send(private, 'newTextureWithDescriptor:offset:', volume, align)
    require(placed and send(placed, 'depth') == 16, 'volume heap placement')
    require(send(placed, 'heap') == private and send(placed, 'heapOffset') == align, 'volume parent')
    require(not send(private, 'newTextureWithDescriptor:offset:', volume, align*2), 'volume bounds')
    # On discrete Vulkan devices, a placed shared image can have its own
    # storage. The placement range and lifetime still belong to the heap.
    send(desc, 'setStorageMode:', 0)
    send(volume, 'setStorageMode:', 0)
    shared_size = send(device, 'heapTextureSizeAndAlignWithDescriptor:', volume)
    shared_align = vm.uc.reg_read(X1)
    send(desc, 'setSize:', shared_size + shared_align)
    shared = send(device, 'newHeapWithDescriptor:', desc)
    shared_image = send(shared, 'newTextureWithDescriptor:offset:', volume, shared_align)
    require(shared_image and send(shared_image, 'depth') == 16, 'shared volume placement')
    require(send(shared_image, 'storageMode') == 0 and send(shared_image, 'heap') == shared,
            'shared volume storage')
    require(not send(shared, 'newTextureWithDescriptor:offset:', volume, shared_align*2), 'shared bounds')
    try:
        send(private, 'newTextureWithDescriptor:offset:', volume, 0)
    except ValueError:
        pass
    else:
        raise AssertionError('mixed heap storage')
    vm.ref(shared, -1)
    require(shared in vm.metal_abi.heaps, 'missing shared volume hold')
    vm.ref(shared_image, -1)
    require(shared not in vm.metal_abi.heaps, 'shared volume lifetime')
    cls = vm.objc.cls('MTLTextureDescriptor')
    tex_desc = send(cls, 'textureBufferDescriptorWithPixelFormat:width:resourceOptions:usage:',
                    53, 32, 32, 1)
    send(tex_desc, 'setAllowGPUOptimizedContents:', 0)
    alignment = send(device, 'minimumTextureBufferAlignmentForPixelFormat:', 53)
    require(alignment and alignment & (alignment-1) == 0, 'texel buffer alignment')
    buf = send(device, 'newBufferWithLength:options:', alignment + 128, 32)
    texture = send(buf, 'newTextureWithDescriptor:offset:bytesPerRow:', tex_desc, alignment, 128)
    require(send(texture, 'textureType') == 9 and send(texture, 'width') == 32, 'typed texture buffer')
    require(send(texture, 'buffer') == buf, 'missing texture parent')
    require([send(buf, 'setPurgeableState:', s) for s in (3, 1, 4, 2, 1)] == [2, 3, 3, 4, 2],
            'resource purgeability transitions')
    vm.ref(buf, -1)
    require(buf in vm.metal_abi.buffers, 'missing texture buffer hold')
    vm.ref(texture, -1)
    require(buf not in vm.metal_abi.buffers, 'texture buffer lifetime')
    # The source is private and is filled earlier on the GPU. A host copy
    # made at encode time would miss that update and overwrite padding.
    depth = vm.obj('MTLTextureDescriptor', dict(textureType=2, width=3, height=2, depth=1,
                   mipmapLevelCount=1, pixelFormat=250, usage=1, arrayLength=1, storageMode=2))
    image = send(device, 'newTextureWithDescriptor:', depth)
    src = send(device, 'newBufferWithLength:options:', 32, 32)
    dst = send(device, 'newBufferWithLength:options:', 32, 0)
    data = send(dst, 'contents')
    vm.uc.mem_write(data, b'x'*32)
    queue = send(device, 'newCommandQueue')
    command = send(queue, 'commandBufferWithUnretainedReferences')
    blit = send(command, 'blitCommandEncoderWithDescriptor:', 0)
    send(blit, 'fillBuffer:range:value:', src, 0, 32, 0x77)
    sp = vm.uc.reg_read(SP)
    stack = vm.alloc(96)
    origin = vm.bytes(bytes(24))
    size = vm.bytes(struct.pack('<3Q', 3, 2, 1))
    try:
        vm.uc.reg_write(SP, stack)
        vm.uc.mem_write(stack, struct.pack('<3Q', 0, 0, origin))
        send(blit, UPLOAD, src, 2, 8, 0, size, image)
        vm.uc.mem_write(stack, struct.pack('<3Q', 6, 10, 0))
        send(blit, DOWNLOAD, image, 0, 0, origin, size, dst)
    finally:
        vm.uc.reg_write(SP, sp)
    send(blit, 'endEncoding')
    send(command, 'commit')
    send(command, 'waitUntilCompleted')
    expected = b'x'*6 + b'w'*6 + b'x'*4 + b'w'*6 + b'x'*10
    require(vm.uc.mem_read(data, 32) == expected, 'ordered unaligned depth copy')
    for p in (src, dst, image, depth, queue, private, placed, volume, desc, device):
        vm.ref(p, -1)
    require(vm.metal_abi.heap_bytes == 0, 'heap accounting')
    print('Shared placement, aliases, bounds, automatic reuse, volume placement, texel buffers and depth copies passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT/'pebble-lab/build/PebbleProbe.app')
    parser.add_argument('--backend', type=Path, default=ROOT/'target/release/reverse_molten.dll')
    parser.add_argument('--gpu', default='')
    options = parser.parse_args()
    vm = Darwin(options.guest, frameworks=True, backend=options.backend, gpu=options.gpu)
    try:
        exercise(vm)
    finally:
        vm.close()
