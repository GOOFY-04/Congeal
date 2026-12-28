"""GPU checks for multisample arrays, heap accounting, render attachments and malformed records."""
import argparse
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from image import require
from runtime import Darwin
from metal_abi import Record
from unicorn.arm64_const import UC_ARM64_REG_D0 as D0


def reject(callback, reason):
    try:
        callback()
    except ValueError as exc:
        require(reason in str(exc), 'unexpected failure ' + str(exc))
        return
    raise AssertionError('accepted invalid ' + reason)


def exercise(vm):
    def send(p, op, *args):
        return vm.dispatch(False, p, vm.objc.sel(op), *args, *([0] * (6 - len(args))))

    dev = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    native = vm.handle(dev, 'MTLDevice')
    print(vm.metal.name(native).decode())
    queue = send(dev, 'newCommandQueue')
    abi = vm.metal_abi
    width, height = 32, 16
    size = width * height

    def descriptor(pixel, samples, layers=1):
        td = send(vm.objc.cls('MTLTextureDescriptor'), 'texture2DDescriptorWithPixelFormat:width:height:mipmapped:',
                  pixel, width, height, 0)
        kind = (8 if layers > 1 else 4) if samples > 1 else (3 if layers > 1 else 2)
        for name, n in (('Usage', 4), ('StorageMode', 2), ('SampleCount', samples),
                        ('TextureType', kind), ('ArrayLength', layers)):
            send(td, 'set'+name+':', n)
        return td

    def make(pixel, samples, layers=1):
        return send(dev, 'newTextureWithDescriptor:', descriptor(pixel, samples, layers))

    def color(desc, i):
        return send(send(desc, 'colorAttachments'), 'objectAtIndexedSubscript:', i)

    def clear(attachment, rgba):
        for i, value in enumerate(rgba):
            vm.uc.reg_write(D0+i, struct.unpack('<Q', struct.pack('<d', value))[0])
        send(attachment, 'setClearColor:')

    def bind(a, src, dst, layer=0):
        send(a, 'setTexture:', src)
        send(a, 'setResolveTexture:', dst)
        send(a, 'setSlice:', layer)
        send(a, 'setLoadAction:', 2)
        send(a, 'setStoreAction:', 2)

    def submit(cmd, desc):
        encoder = send(cmd, 'renderCommandEncoderWithDescriptor:', desc)
        send(encoder, 'endEncoding')
        send(cmd, 'commit')
        send(cmd, 'waitUntilCompleted')
        require(send(cmd, 'status') == 4, 'incomplete resolve')

    td = descriptor(70, 4, 2)
    new = lambda: send(dev, 'newTextureWithDescriptor:', td)
    before = abi.texture_bytes
    for key, value, original, reason in (('StorageMode', 1, 2, 'private storage'),
                                         ('MipmapLevelCount', 2, 1, 'one uncompressed mip'),
                                         ('SampleCount', 1, 4, 'texture type'),
                                         ('TextureType', 3, 8, 'texture type'),
                                         ('TextureType', 4, 8, 'layer count')):
        send(td, 'set'+key+':', value)
        reject(new, reason)
        send(td, 'set'+key+':', original)
    require(before == abi.texture_bytes, 'failed allocation changed budget')
    n = send(dev, 'heapTextureSizeAndAlignWithDescriptor:', td)
    require(n >= size*4*4*2, 'undersized heap requirement')
    hd = send(vm.objc.cls('MTLHeapDescriptor'), 'new')
    send(hd, 'setSize:', n)
    heap = send(dev, 'newHeapWithDescriptor:', hd)
    src = send(heap, 'newTextureWithDescriptor:', td)
    require(src and send(src, 'allocatedSize') == n and send(src, 'sampleCount') == 4 and
            abi.texture_bytes-before == size*4*4*2 and not send(heap, 'newTextureWithDescriptor:', td),
            'multisample heap accounting')
    view = send(src, 'newTextureViewWithPixelFormat:', 70)
    require(send(view, 'sampleCount') == 4 and send(view, 'textureType') == 8, 'view lost samples')
    reject(lambda: abi._texture_view(src, 70, 2, 0, 1, 1, 1), 'sample count')
    dst = make(70, 1, 2)
    desc = send(vm.objc.cls('MTLRenderPassDescriptor'), 'new')
    first, last = color(desc, 0), color(desc, 7)
    bind(first, src, dst)
    bind(last, view, dst, 1)
    send(last, 'setResolveSlice:', 1)
    clear(first, (1, 0, 1, 1))
    clear(last, (0, 1, 1, 0))
    cmd = send(queue, 'commandBuffer')
    state = vm.handle(cmd, 'MTLCommandBuffer')
    for k, v, good, reason in (('ResolveTexture', 0, dst, 'missing resolve'),
                                ('ResolveTexture', src, dst, 'resolve target'),
                                ('ResolveLevel', 1 << 32, 0, 'subresource'),
                                ('ResolveSlice', 2, 1, 'subresource'),
                                ('StoreAction', 5, 2, 'store action')):
        send(last, 'set'+k+':', v)
        reject(lambda: send(cmd, 'renderCommandEncoderWithDescriptor:', desc), reason)
        require(not state['records'] and not state['targets'], 'rejected pass modified command')
        send(last, 'set'+k+':', good)
    reject(lambda: send(last, 'setResolveDepthPlane:', 1), '3D')
    submit(cmd, desc)
    for layer, pattern in enumerate((bytes((255,0,255,255)), bytes((0,255,255,0)))):
        require(abi.blit_readback(dst, layer) == pattern * size, 'array resolve differs')
    print('PASS two color slots, array view, heap and two resolved slices')

    depth, single = make(252, 4), make(252, 1)
    depth_pass = send(vm.objc.cls('MTLRenderPassDescriptor'), 'new')
    z = send(depth_pass, 'depthAttachment')
    bind(z, depth, single)
    send(z, 'setDepthResolveFilter:', 0)
    reject(lambda: send(z, 'setDepthResolveFilter:', 3), 'depth resolve filter')
    vm.uc.reg_write(D0, struct.unpack('<Q', struct.pack('<d', .375))[0])
    send(z, 'setClearDepth:')
    submit(send(queue, 'commandBuffer'), depth_pass)
    require(abi.blit_readback(single) == struct.pack('<f', .375)*size, 'depth sample zero differs')
    print('PASS Depth32Float sample zero over', size, 'pixels')

    combined = make(260, 4)
    combined_desc = descriptor(260, 1)
    send(combined_desc, 'setUsage:', 4 | 1 | 16)
    resolved = send(dev, 'newTextureWithDescriptor:', combined_desc)
    both = send(vm.objc.cls('MTLRenderPassDescriptor'), 'new')
    z, s = (send(both, field+'Attachment') for field in ('depth', 'stencil'))
    for a in (z, s):
        bind(a, combined, resolved)
    vm.uc.reg_write(D0, struct.unpack('<Q', struct.pack('<d', .25))[0])
    send(z, 'setClearDepth:')
    send(s, 'setClearStencil:', 0x65)
    send(s, 'setStencilResolveFilter:', 0)
    reject(lambda: send(s, 'setStencilResolveFilter:', 1), 'sample zero')
    submit(send(queue, 'commandBuffer'), both)
    for option, unit, value in ((1, 4, struct.pack('<f', .25)), (2, 1, b'e')):
        def encode(rec, dst):
            rec.op, rec.a, rec.b = 9, abi.textures[resolved], dst
            rec.args[:6] = 0, 256, 0, width, height, 1
            rec.args[11] = option
        raw = abi._download(native, 256*height, encode)
        for y in range(height):
            require(raw[y*256:y*256+width*unit] == value*width, 'combined aspect differs')
    print('PASS combined depth and stencil sample zero, separate aspect readbacks')

    view = 'newTextureViewWithPixelFormat:'
    reject(lambda: send(single, view, 261), 'stencil view requires')
    charged = abi.texture_bytes
    stencil = send(resolved, view, 261)
    require(send(stencil, 'pixelFormat') == 261 and send(stencil, 'parentTexture') == resolved,
            'incorrect stencil aspect view')
    require(abi.texture_bytes == charged, 'stencil alias double charged')
    require(abi.blit_readback(stencil) == b'e'*size, 'stencil aspect view differs')
    vm.ref(stencil, -1)
    print('PASS X32_Stencil8 view matched the resolved D32S8 stencil aspect')

    api = abi.lib
    q = vm.metal.checked(api.rm_object(native, 1, 64))
    try:
        def invalid(reason, *rows):
            records = (Record*len(rows))(*rows)
            cb = api.rm_record(q, records, len(rows))
            if cb:
                vm.metal.destroy(cb)
                raise AssertionError('malformed render prefix accepted')
            require(reason in vm.metal.last_error().decode(), 'wrong rejection for ' + reason)
        target = Record(op=57, a=abi.textures[dst])
        render = Record(op=3, a=abi.textures[src])
        invalid('missing Render', target)
        invalid('expected Render', target, Record(op=1))
        invalid('invalid resolve attachment', Record(op=57, slot=10, a=target.a))
        invalid('invalid resolve attachment', Record(op=57))
        invalid('duplicate resolve slot', target, target, render)
        invalid('unexpected resolve texture', target, render)
        invalid('without a matching attachment', Record(op=57, slot=7, a=target.a), render)
        render.args[1] = 2
        invalid('missing resolve texture', render)
        target.args[0] = 1 << 32
        invalid('exceeds 32 bits', target, render)
        target.args[0], target.args[2] = 0, 1
        invalid('invalid color resolve filter', target, render)
        layered = Record(op=62)
        invalid('missing Render', layered)
        invalid('duplicate render extent', Record(op=61), layered, render)
        for layers in (0, 1, 1 << 32):
            layered.args[2] = layers
            invalid('exceeds 32 bits' if layers > 1 else 'invalid layered render length', layered, render)
        print('PASS fifteen malformed raw attachment streams rejected before commit')
    finally:
        vm.metal.destroy(q)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--guest', type=Path, default=ROOT/'target/guest-compute/Compute Demo.app')
    parser.add_argument('--backend', type=Path, default=ROOT/'target/release/reverse_molten.dll')
    parser.add_argument('--gpu', default='')
    args = parser.parse_args()
    machine = Darwin(args.guest, diagnostic=True, frameworks=True, backend=args.backend.resolve(), gpu=args.gpu)
    try:
        exercise(machine)
    finally:
        machine.close()
