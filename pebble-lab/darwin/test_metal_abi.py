"""Verify ARM64 texture, star and mesh data from Pebble.app by GPU blit.

This starts at the original Swift method with a minimal renderer instance.
It does not initialize pipelines, render a frame, or drive the application UI.
"""
import hashlib
import io
import math
import struct
import sys

from runtime import BASE, Darwin, STACK
from unicorn import UcError
from unicorn.arm64_const import (
    UC_ARM64_REG_X20 as SELF, UC_ARM64_REG_X1 as X1, UC_ARM64_REG_X19 as X19,
    UC_ARM64_REG_X21 as X21, UC_ARM64_REG_X26 as X26, UC_ARM64_REG_X29 as X29,
    UC_ARM64_REG_D9 as D9, UC_ARM64_REG_PC as PC, UC_ARM64_REG_SP as SP,
)


def check(condition, why):
    if not condition:
        raise AssertionError(why)


def mix(x):
    mask = (1 << 32) - 1
    x &= mask
    x = ((x ^ (x >> 16)) * 0x85ebca6b) & mask
    x = ((x ^ (x >> 13)) * 0xc2b2ae35) & mask
    return x ^ (x >> 16)


def reference():
    """Independent, test-only evaluation of the periodic three-octave noise."""
    def smooth(x):
        return x*x*(3-2*x)

    values = [0.] * (128 * 128)
    for n, weight in ((8, .55), (16, .3), (32, .15)):
        seed = 31337 ^ (n * 0x9e3779b9)
        grid = [[mix(mix(seed ^ (x*0x27d4eb2d)) ^ (y*0x165667b1)) / 2**32
                 for x in range(n)] for y in range(n)]
        step = 128 // n
        for y in range(128):
            j, dy = divmod(y, step)
            row, next_row = grid[j], grid[(j+1) % n]
            t = smooth(dy / step)
            for x in range(128):
                i, dx = divmod(x, step)
                k = (i + 1) % n
                s = smooth(dx / step)
                top = row[i] * (1-s) + row[k] * s
                bottom = next_row[i] * (1-s) + next_row[k] * s
                values[128*y + x] += weight * (top * (1-t) + bottom * t)
    return b''.join(b'\xff'*4 if val > .56 else b'\0\0\0\xff' for val in values)


def bounds(vm, tex, expected):
    region = vm.bytes(struct.pack('<6Q', 3, 7, 0, 4, 3, 1))
    dst = vm.bytes(b'\x5a' * 60)
    get = 'getBytes:bytesPerRow:fromRegion:mipmapLevel:'
    vm.metal_abi.send(tex, get, (dst, 20, region, 0))
    for y in range(3):
        start = 4 * ((7+y)*128 + 3)
        check(vm.uc.mem_read(dst+20*y, 20) == expected[start:start+16] + b'\x5a'*4,
              'bad subregion or row padding')
    overflow = vm.bytes(struct.pack('<6Q', 125, 7, 0, 4, 3, 1))
    for ptr, pitch, level in ((overflow, 20, 0), (region, 15, 0), (region, 20, 1)):
        try:
            vm.metal_abi.send(tex, get, (dst, pitch, ptr, level))
        except ValueError:
            continue
        raise AssertionError('invalid Metal region accepted')
    print('PASS subregion, padding, coordinate, pitch and level bounds')


def stars(vm, renderer, obj):
    image = vm.image.symbols
    bridge = vm.metal_abi
    pc, = [pc for name, pc in image.items() if
           name.startswith(renderer + '10buildStars') and name.endswith('LLyyF')]
    vm.uc.reg_write(SELF, obj)
    vm.call(pc)
    ptr = vm.abi.get(obj + vm.abi.get(image[renderer + '11starsBufferSo9MTLBuffer_pSgvpWvd']))
    count = vm.abi.get(obj + vm.abi.get(image[renderer + '9starCountSivpWvd']))
    length = bridge.send(ptr, 'length', ())
    check(count == 1300 and length == count*16, 'stars buffer layout')
    check(vm.events['msg.newBufferWithBytes:length:options:'] == 1, 'star buffer upload')
    check(not bridge.buffers[ptr]['address'], 'premature mapping')
    gpu = bridge.blit_buffer(ptr, 0, length)
    check(bridge.blit_status == 4, 'stars blit completion')
    addr = bridge.send(ptr, 'contents', ())
    check(vm.uc.mem_read(addr, length) == gpu, 'stars CPU/GPU mismatch')
    # Reconstruct the sphere directly from z and azimuth, independently of
    # the guest's sin(acos(z)) and cos(acos(z)) calculations.
    for i, (x, y, z, brightness) in enumerate(struct.iter_unpack('<ffff', gpu)):
        seed = mix(777 ^ (i * 0x27d4eb2d))
        angle = math.tau * mix(seed) / 2**32
        height = mix(seed ^ 0x165667b1) / 2**31 - 1
        radius = math.sqrt(1 - height*height)
        intensity = mix(seed ^ (2 * 0x165667b1)) / 2**32
        check(abs(x - radius*math.cos(angle)) < 1e-6 and abs(y - height) < 1e-6 and
              abs(z - radius*math.sin(angle)) < 1e-6 and abs(brightness - intensity) < 1e-6,
              'star position or intensity %d' % i)
    print('PASS ARM64 WorldRenderer.buildStars at %#x, %d stars, %d bytes, SHA256 %s' %
          (pc, count, length, hashlib.sha256(gpu).hexdigest()))


def mesh(vm, device):
    bridge, abi = vm.metal_abi, vm.abi
    prefix = '_$s6Pebble9MeshArenaC'
    image = vm.image.symbols
    meta = image[prefix + 'N']
    obj = abi.allocate(meta, vm.objc.records[meta].instance_size, abi.get(meta + 52, 'H'))
    # Initialize only the instance's device and empty array fields.
    abi.put(obj + 16, '4Q', device, *([abi.empty['array']]*3))
    vm.uc.reg_write(SELF, obj)
    before = vm.top
    for size, expected in ((249, 0), (512, 256), (1, 768)):
        page = vm.call(prefix + '5allocySi4page_Si6offsettSiF', size)
        check(page == 0 and vm.uc.reg_read(X1) == expected, 'mesh suballocation')
    pages = abi.get(obj + abi.get(image[prefix + '5pagesSaySo9MTLBuffer_pGvpWvd']))
    check(abi.get(pages + 16) == 1 and vm.events['msg.newBufferWithLength:options:'] == 1,
          'mesh page reuse')
    buf = abi.get(pages + 32)
    n = bridge.send(buf, 'length', ())
    check(n == 32 << 20 and not bridge.buffers[buf]['address'], 'lazy mesh page')
    addr = bridge.send(buf, 'contents', ())
    check(addr == bridge.send(buf, 'contents', ()) and vm.top - before < 65536,
          'duplicate mapping or full guest heap copy')
    for offset, data in ((0, b'mesh'), (256, b'second entry'), (n-4, b'tail')):
        vm.uc.mem_write(addr + offset, data)
        check(bridge.blit_buffer(buf, offset, len(data)) == data, 'GPU mesh copy')
    for off, size in ((0, 0), (n-4, 8), (3, 8)):
        try:
            bridge.blit_buffer(buf, off, size)
        except ValueError:
            continue
        raise AssertionError('invalid buffer blit')
    vm.ref(buf, -1)
    check(buf not in bridge.buffers, 'buffer was not released')
    try:
        vm.uc.mem_read(addr, 4)
    except UcError:
        pass
    else:
        raise AssertionError('stale MTLBuffer mapping')
    print('PASS ARM64 MeshArena.alloc 32 MiB, page reuse, GPU copies, bounds and unmap')


def rgba(vm, raw):
    ptr = vm.abi.array('s5UInt8V', len(raw), len(raw))
    vm.uc.mem_write(ptr + 32, raw)
    return ptr


def images(vm, renderer, obj):
    """Supply decoded pixels to the game, testing only its texture upload."""
    from PIL import Image
    from foundation import RESOURCES
    bridge = vm.metal_abi
    method = renderer + '16makeImageTextureySo10MTLTexture_pSgAA9RGBAImageVF'
    for name, size in [('logo.png', (2548, 541)), ('title-bg.png', (3420, 2146))]:
        encoded = vm.foundation._file(RESOURCES + '/' + name)
        with Image.open(io.BytesIO(encoded), formats=['PNG']) as im:
            check(im.size == size, 'unexpected bundled image dimensions')
            raw = im.convert('RGBA').tobytes()
        pixels = rgba(vm, raw)
        vm.uc.reg_write(SELF, obj)
        tex = vm.call(method, *size, pixels)
        check(tex and bridge.uploads[-1] == (tex, 0, pixels + 32, 4*size[0], len(raw)),
              'MTLTexture upload parameters')
        check(bridge.readback(tex) == raw, 'large region transfer')
        check(bridge.blit_readback(tex) == raw and bridge.blit_status == 4, 'image GPU blit')
        vm.abi.ref(pixels, -1)
        vm.ref(tex, -1)
        print('PASS ARM64 makeImageTexture %s %dx%d, %d bytes, GPU blit' %
              (name, *size, len(raw)))


def animation_blits(vm, renderer, obj, tex, layers):
    """Run the original inlined tickTileAnimations + flushAtlasUploads code.

    The two synthetic animations use different slices, one discrete frame
    transition and one 50% interpolation. No instructions are replaced.
    """
    bridge, abi, uc = vm.metal_abi, vm.abi, vm.uc
    image = vm.image.symbols
    iv = vm.objc.records[image[renderer+'N']].ivars
    tile = abi.local_type(image['_$s6Pebble13TileAnimationVMn'])
    check(abi.layout[tile][:2] == (25, 32), 'unexpected TileAnimation layout')
    anim = abi.array(tile, 2, 2)
    times = abi.array('Si_Sit', 2, 2)
    abi.put(times+32, '4Q', 0, 0, 0, 0)
    n = len(layers[0])
    expected = layers.copy()
    for i, layer in enumerate((1, 3)):
        frames = abi.array('Says5UInt8VG', 2, 2)
        abi.put(frames+32, 'QQ', rgba(vm, bytes(n)), rgba(vm, bytes([60*layer])*n))
        order = abi.array('Si_Sit', 2, 2)
        abi.put(order+32, '4Q', 0, 1+i, 1, 1)
        abi.put(anim+32+i*32, 'QQQB', layer, frames, order, i)
        expected[layer] = bytes([60*layer//(1+i)])*n
    abi.put(obj+iv['tileAnimations'].offset, 'Q', anim)
    abi.put(obj+iv['animState'].offset, 'Q', times)
    abi.put(obj+iv['animScratch'].offset, 'Q', abi.empty['array'])
    pending = obj+iv['pendingAtlasUploads'].offset
    abi.put(pending, 'Q', abi.empty['array'])
    device = vm.handle(tex, 'MTLTexture')['device']
    queue = vm.obj('MTLCommandQueue', device)
    cmd = vm.encoder.send(queue, 'commandBuffer', ())
    initial = set(bridge.buffers)
    # The release image inlines both methods in draw(in:). Seed the live
    # registers and frame locals around this range only, including dt=50 ms.
    begin, end = 0x10000a178, 0x10000a3c0
    check(abi.get(begin, 'I') == 0xf87a6ab4 and abi.get(end-4, 'I') == 0x940f2c53,
          'unexpected ARM64 draw(in:) layout')
    frame = vm.alloc(512)
    abi.put(frame+64, 'Q', cmd)
    abi.put(frame+96, 'Q', obj)
    uc.reg_write(X19, frame)
    uc.reg_write(X21, frame)
    uc.reg_write(X26, 96)
    uc.reg_write(X29, STACK+0x1fff00)
    uc.reg_write(SP, STACK+0x1ffa00)
    uc.reg_write(D9, int.from_bytes(struct.pack('<d', 50), 'little'))
    uc.emu_start(begin, end, count=500000)
    check(uc.reg_read(PC) == end and abi.get(pending) == abi.empty['array'],
          'guest did not flush pending uploads')
    state = vm.handle(cmd, 'MTLCommandBuffer')
    check([(r.op, r.args[10]) for r in state['records']] == [(1, 0), (8, 1), (8, 3), (4, 0)]
          and not state['encoder'], 'guest blit encoding')
    check(len(set(bridge.buffers)-initial) == 2, 'staging buffers not retained')
    for i in (1, 3):
        check(bridge.blit_readback(tex, i) == layers[i], 'texture changed before commit')
    vm.encoder.send(cmd, 'commit', ())
    check(state['status'] == 4, 'GPU blit failed')
    for i, raw in enumerate(expected):
        check(bridge.blit_readback(tex, i) == raw, 'bad GPU animation layer %d' % i)
    check(set(bridge.buffers) == initial, 'staging buffers not released')
    print('PASS ARM64 tickTileAnimations + flushAtlasUploads, GPU slices 1 and 3, 50% blend')


def resize(vm, renderer, obj):
    abi, bridge = vm.abi, vm.metal_abi
    iv = vm.objc.records[vm.image.symbols[renderer+'N']].ivars
    vm.uc.reg_write(SELF, obj)
    vm.call(renderer+'6resizeyySi_SitF', 64, 48)
    for key in ('ultraA', 'ultraB'):
        tex = abi.get(obj+iv[key].offset)
        desc = vm.handle(tex, 'MTLTexture')
        check(desc['storageMode'] == 2 and desc['pixelFormat'] == 115 and
              bridge.texture_sizes[tex] == 32*24*8, 'RGBA16Float storage')
    dummy = abi.get(obj+iv['ultraDummy'].offset)
    expected = struct.pack('<4e', 0, 0, 0, 1)
    check(bridge.readback(dummy) == expected and bridge.blit_readback(dummy) == expected,
          'half-float dummy upload')
    print('PASS ARM64 WorldRenderer.resize, two RGBA16Float targets + 1x1 half-float GPU blit')


def atlas_and_shadow(vm, renderer, obj):
    bridge, abi = vm.metal_abi, vm.abi
    image = vm.image.symbols
    # Supply a small synthetic slice array to the original atlas uploader.
    # The much larger procedural atlas generator is a separate workload.
    count, size = 4, 16
    layers = [bytes((i*41, 0, 255, 255)) * (size*size) for i in range(count)]
    slices = abi.array('Says5UInt8VG', count, count)
    for i, raw in enumerate(layers):
        abi.put(slices + 32 + i*8, 'Q', rgba(vm, raw))
    vm.uc.reg_write(SELF, obj)
    atlas, = [pc for name, pc in image.items() if name.startswith(renderer + '16makeAtlasTexture')]
    vm.call(atlas, slices, size)
    tex = abi.get(obj + abi.get(image[renderer + '12atlasTextureSo10MTLTexture_pSgvpWvd']))
    desc = vm.handle(tex, 'MTLTexture')
    check(desc['textureType'] == 3 and desc['arrayLength'] == count and
          abi.get(obj + abi.get(image[renderer + '8atlasResSivpWvd'])) == size, 'texture array')
    for i, raw in enumerate(layers):
        check(bridge.readback(tex, i) == raw and bridge.blit_readback(tex, i) == raw,
              'array layer %d' % i)
    try:
        bridge.readback(tex, count)
    except ValueError:
        pass
    else:
        raise AssertionError('out-of-bounds layer accepted')
    print('PASS ARM64 makeAtlasTexture, four test layers, individual GPU blits and slice bounds')
    animation_blits(vm, renderer, obj, tex, layers)
    vm.uc.reg_write(SELF, obj)
    shadow, = [pc for name, pc in image.items() if name.startswith(renderer + '11buildShadow')]
    vm.call(shadow, 2048)
    tex = abi.get(obj + abi.get(image[renderer + '13shadowTextureSo10MTLTexture_pSgvpWvd']))
    sampler = abi.get(obj + abi.get(image[renderer + '13shadowSamplerSo15MTLSamplerState_pSgvpWvd']))
    desc = vm.handle(tex, 'MTLTexture')
    check(desc['pixelFormat'] == 252 and desc['storageMode'] == 2 and desc['usage'] == 5 and
          desc['width'] == desc['height'] == 2048 and tex in bridge.textures, 'depth target')
    check(vm.handle(sampler, 'MTLSamplerState')['compareFunction'] == 3, 'shadow compare')
    try:
        bridge.readback(tex)
    except ValueError:
        pass
    else:
        raise AssertionError('direct CPU access to private texture accepted')
    print('PASS ARM64 buildShadow, 2048x2048 private Depth32Float and compare sampler')


def run(path, png=None):
    vm = Darwin(path, frameworks=True, diagnostic=True)
    try:
        bridge = vm.metal_abi
        renderer = '_$s6Pebble13WorldRendererC'
        image = vm.image.symbols
        methods = [pc for name, pc in image.items() if
                   name.startswith(renderer + '11buildClouds') and name.endswith('LLyyF')]
        check(len(methods) == 1, 'unique WorldRenderer.buildClouds implementation')
        device = vm.service('MTLCreateSystemDefaultDevice', *([0]*8))
        gpu = vm.metal.name(vm.handle(device, 'MTLDevice')).decode()
        check('RTX 4060' in gpu, 'unexpected GPU')
        # Swift class metadata and instance size from the original image.
        # Only device and cloudTexture are accessed by this method.
        meta = image[renderer + 'N']
        size = vm.objc.records[meta].instance_size
        mask = vm.abi.get(meta + 52, 'H')
        device_offset = vm.abi.get(image[renderer + '6deviceSo9MTLDevice_pvpWvd'])
        offset = vm.abi.get(image[renderer + '12cloudTextureSo10MTLTexture_pSgvpWvd'])
        check((size, mask, device_offset, offset) == (784, 15, 16, 544), 'unexpected renderer layout')
        obj = vm.abi.allocate(meta, size, mask)
        vm.abi.put(obj + device_offset, 'Q', device)
        vm.uc.reg_write(SELF, obj)
        vm.call(methods[0])
        tex = vm.abi.get(obj + offset)
        desc = vm.handle(tex, 'MTLTexture')
        check(desc == dict(width=128, height=128, depth=1, pixelFormat=70, usage=1, storageMode=0,
                           mipmapLevelCount=1, arrayLength=1, sampleCount=1, textureType=2,
                           cpuCacheMode=0, hazardTrackingMode=0, allowGPUOptimizedContents=1,
                           device=device), 'guest texture descriptor')
        check(len(bridge.uploads) == 1, 'expected one guest upload')
        handle, level, src, pitch, length = bridge.uploads[0]
        check((handle, level, pitch, length) == (tex, 0, 512, 65536), 'guest upload ABI')
        check(image['_$s10PebbleCore5hash2ys6UInt32VAD_S2iADtF'] in vm.blocks, 'guest hash2')
        for op in ('texture2DDescriptorWithPixelFormat:width:height:mipmapped:', 'setUsage:',
                   'newTextureWithDescriptor:', 'replaceRegion:mipmapLevel:withBytes:bytesPerRow:'):
            check(vm.events['msg.' + op] == 1, 'missing Metal call ' + op)
        # Guest arena bytes persist through vm.close even after Swift ARC release.
        raw = bytes(vm.uc.mem_read(src, length))
        expected = reference()
        check(raw == expected, 'guest clouds differ from independent reference')
        print('PASS ARM64 WorldRenderer.buildClouds at %#x on %s' % (methods[0], gpu))
        check(bridge.readback(tex) == expected, 'rm_region readback mismatch')
        pixels = bridge.blit_readback(tex)
        check(bridge.blit_status == 4 and pixels == expected, 'GPU blit download mismatch')
        print('PASS 128x128 RGBA8, %d white texels, %d bytes, GPU status %d, SHA256 %s' %
              (pixels[::4].count(255), len(pixels), bridge.blit_status, hashlib.sha256(pixels).hexdigest()))
        bounds(vm, tex, expected)
        stars(vm, renderer, obj)
        mesh(vm, device)
        images(vm, renderer, obj)
        resize(vm, renderer, obj)
        atlas_and_shadow(vm, renderer, obj)
        if png:
            from PIL import Image
            Image.frombytes('RGBA', (128, 128), pixels).save(png, format='PNG')
    finally:
        vm.close()
    check(not bridge.textures and not bridge.buffers and
          bridge.texture_bytes == bridge.buffer_bytes == 0,
          'native resources still held after VM close')


if __name__ == '__main__':
    run(sys.argv[1] if len(sys.argv) > 1 else BASE/'input/actions-48993928041/Pebble.app',
        sys.argv[2] if len(sys.argv) > 2 else None)
