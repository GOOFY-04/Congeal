"""Exercise Metal render attachment subresources through Objective-C and real Vulkan readback."""

import argparse
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'pebble-lab/darwin'))
from runtime import Darwin  # noqa: E402
from image import require  # noqa: E402
from unicorn.arm64_const import UC_ARM64_REG_D0 as D0  # noqa: E402


def exercise(vm):
    def send(p, op, *args):
        return vm.dispatch(False, p, vm.objc.sel(op), *args, *([0] * (6 - len(args))))

    device = vm.service('MTLCreateSystemDefaultDevice', *([0] * 8))
    native = vm.handle(device, 'MTLDevice')
    print(vm.metal.name(native).decode())
    queue = send(device, 'newCommandQueue')
    abi = vm.metal_abi

    def texture(pixel, width, height, private=False):
        desc = vm.obj(
            'MTLTextureDescriptor',
            dict(
                pixelFormat=pixel,
                width=width,
                height=height,
                mipmapLevelCount=3,
                arrayLength=3,
                textureType=3,
                usage=4,
                storageMode=2 if private else 0,
            ),
        )
        return send(device, 'newTextureWithDescriptor:', desc)

    def descriptor():
        return send(vm.objc.cls('MTLRenderPassDescriptor'), 'new')

    def color(desc, index):
        return send(send(desc, 'colorAttachments'), 'objectAtIndexedSubscript:', index)

    def bind(attachment, tex, level, layer):
        send(attachment, 'setTexture:', tex)
        send(attachment, 'setLevel:', level)
        send(attachment, 'setSlice:', layer)
        send(attachment, 'setDepthPlane:', 0)
        send(attachment, 'setLoadAction:', 2)
        send(attachment, 'setStoreAction:', 1)
        require(
            (send(attachment, 'level'), send(attachment, 'slice'), send(attachment, 'depthPlane'))
            == (level, layer, 0),
            'attachment selector round-trip',
        )

    def submit(cmd, enc):
        send(enc, 'endEncoding')
        send(cmd, 'commit')
        send(cmd, 'waitUntilCompleted')
        require(send(cmd, 'status') == 4, 'incomplete render command')

    def reject(rpd, expected):
        cmd = send(queue, 'commandBuffer')
        try:
            send(cmd, 'renderCommandEncoderWithDescriptor:', rpd)
        except ValueError as error:
            require(expected in str(error), f'unexpected rejection: {error}')
        else:
            raise AssertionError(f'accepted invalid descriptor: {expected}')
        finally:
            vm.encoder._cancel(cmd)

    targets = [texture(70, 44, 28), texture(70, 22, 14)]
    depth = texture(252, 22, 14, True)
    combined = texture(260, 22, 14, True)
    check = descriptor()
    require(send(check, 'renderTargetArrayLength') == 1, 'default render target length')
    for count in (0, 2, 1):
        send(check, 'setRenderTargetArrayLength:', count)
        require(send(check, 'renderTargetArrayLength') == count, 'array length round trip')
    for count in (-1, 1 << 32):
        try:
            send(check, 'setRenderTargetArrayLength:', count)
        except ValueError as error:
            require('array length' in str(error), 'unexpected array-length rejection')
        else:
            raise AssertionError('unsupported array rendering accepted')
    c0, c1 = color(check, 0), color(check, 1)
    d, s = send(check, 'depthAttachment'), send(check, 'stencilAttachment')
    for attachment in (c0, c1, d, s):
        require(
            all(send(attachment, key) == 0 for key in ('level', 'slice', 'depthPlane')),
            'default subresource',
        )
        if attachment in (c0, c1):
            send(attachment, 'setDepthPlane:', 1)
            require(send(attachment, 'depthPlane') == 1, 'color depth plane round trip')
            send(attachment, 'setDepthPlane:', 0)
            continue
        try:
            send(attachment, 'setDepthPlane:', 1)
        except ValueError as error:
            require('3D' in str(error), 'unexpected depth-plane rejection')
        else:
            raise AssertionError('accepted nonzero depth plane')
    for attachment, tex in ((c0, targets[0]), (c1, targets[1]), (d, depth)):
        for value in (-1, 3, 1 << 32):
            bind(attachment, tex, value, 0)
            reject(check, 'attachment level')
            bind(attachment, tex, 0, value)
            reject(check, 'attachment slice')
        send(attachment, 'setTexture:', 0)
    bind(c0, targets[0], 2, 1)
    bind(c1, targets[1], 0, 2)
    reject(check, 'dimensions')
    bind(c1, targets[1], 1, 2)
    bind(d, depth, 0, 1)
    reject(check, 'dimensions')
    bind(d, combined, 1, 1)
    for mip, layer in ((1, 2), (0, 1)):
        bind(s, combined, mip, layer)
        reject(check, 'subresources differ')
    bind(s, combined, 1, 1)
    cmd = send(queue, 'commandBuffer')
    submit(cmd, send(cmd, 'renderCommandEncoderWithDescriptor:', check))
    print('PASS color, depth and stencil selectors, ranges, dimension checks and shared D32S8 clear')

    # Initialize every subresource independently, including unselected siblings.
    def contents(tex, level, layer, data=None):
        width, height = [max(1, send(tex, key) >> level) for key in ('width', 'height')]
        region = (0, 0, 0, width, height, 1)
        if data is None:
            return abi._region(tex, region, level, 0, width * 4, False, layer)
        abi._region(tex, region, level, vm.bytes(data), width * 4, True, layer)

    originals = {}
    for slot, tex in enumerate(targets):
        for level in range(3):
            for layer in range(3):
                pixels = (send(tex, 'width') >> level) * (send(tex, 'height') >> level)
                data = bytes((16 + slot, 32 + level, 48 + layer, 64)) * pixels
                contents(tex, level, layer, data)
                originals[slot, level, layer] = data

    # Mip 2 of 44x28 and mip 1 of 22x14 both produce an 11x7 viewport.
    source = (ROOT / 'tests/mrt.metal').read_bytes()
    lib = vm.obj('MTLLibrary', vm.metal.checked(vm.metal.library(native, source, len(source), 1)))
    pd = send(vm.objc.cls('MTLRenderPipelineDescriptor'), 'new')
    for stage in ('Vertex', 'Fragment'):
        fn = send(lib, 'newFunctionWithName:', vm.kit.nsstring('mrt_' + stage.lower()))
        send(pd, f'set{stage}Function:', fn)
    rpd = descriptor()
    for i, (level, layer) in enumerate(((2, 1), (1, 2))):
        send(color(pd, i), 'setPixelFormat:', 70)
        bind(color(rpd, i), targets[i], level, layer)
    state = send(device, 'newRenderPipelineStateWithDescriptor:error:', pd, vm.alloc(8))
    require(state, 'MRT pipeline rejected')
    cmd = send(queue, 'commandBuffer')
    enc = send(cmd, 'renderCommandEncoderWithDescriptor:', rpd)
    # The encoder must have captured the selected mips, slices and viewport.
    for slot in range(2):
        bind(color(rpd, slot), targets[slot], 0, 0)
    viewport = [r for r in vm.handle(cmd, 'MTLCommandBuffer')['records'] if r.op == 33]
    require(len(viewport) == 1 and tuple(viewport[0].floats) == (0, 0, 11, 7, 0, 1), 'wrong mip viewport')
    send(enc, 'setRenderPipelineState:', state)
    # Prebinding for other shader stages must not overwrite a vertex-stage binding.
    command = vm.handle(cmd, 'MTLCommandBuffer')
    sampler = send(device, 'newSamplerStateWithDescriptor:', send(vm.objc.cls('MTLSamplerDescriptor'), 'new'))
    inactive = send(device, 'newBufferWithLength:options:', 256, 0)
    send(enc, 'setVertexSamplerState:atIndex:', sampler, 0)
    before = len(command['records'])
    for stage, offset in (('Object', 32), ('Mesh', 64)):
        send(enc, f'set{stage}SamplerState:atIndex:', sampler, 0)
        send(enc, f'set{stage}SamplerState:atIndex:', 0, 0)
        send(enc, f'set{stage}Texture:atIndex:', targets[0], 0)
        send(enc, f'set{stage}Buffer:offset:atIndex:', inactive, 0, 0)
        send(enc, f'set{stage}BufferOffset:atIndex:', offset, 0)
        try:
            send(enc, f'set{stage}BufferOffset:atIndex:', 256, 0)
        except ValueError as error:
            require('offset' in str(error), 'unexpected offset rejection')
        else:
            raise AssertionError('out-of-range stage offset accepted')
    require(command['samplers'][27, 0] == sampler and len(command['records']) == before,
            'inactive shader stage affected vertex pipeline')
    for stage, offset in (('Object', 32), ('Mesh', 64)):
        require(command['extraStages'][stage, 'MTLBuffer', 0] == (inactive, offset),
                'inactive buffer binding corrupted')
    vm.ref(inactive, -1)
    require(inactive in abi.buffers, 'encoder dropped prebound buffer')
    send(enc, 'drawPrimitives:vertexStart:vertexCount:', 3, 0, 3)
    submit(cmd, enc)
    require(inactive not in abi.buffers, 'encoder leaked prebound buffer')
    require(vm.encoder.completed_draws == 1, 'missing MRT draw')
    originals[0, 2, 1] = b'\xff\xff\x00\xff' * 77
    originals[1, 1, 2] = b'\x00\xff\xff\xff' * 77
    for (slot, level, layer), data in originals.items():
        actual = contents(targets[slot], level, layer)
        require(actual == data, f'color {slot} mip {level} slice {layer} differs')
    print(
        'PASS MRT mip and slice selection, 2 x 77 pixels, 16 unchanged siblings and descriptor snapshot'
    )

    # Render both layers with one instanced draw starting at a nonzero slice.
    source = (ROOT / 'tests/layered.metal').read_bytes()
    lib = vm.obj('MTLLibrary', vm.metal.checked(vm.metal.library(native, source, len(source), 1)))
    pd = send(vm.objc.cls('MTLRenderPipelineDescriptor'), 'new')
    for stage in ('Vertex', 'Fragment'):
        fn = send(lib, 'newFunctionWithName:', vm.kit.nsstring('layered_' + stage.lower()))
        send(pd, f'set{stage}Function:', fn)
    send(color(pd, 0), 'setPixelFormat:', 70)
    state = send(device, 'newRenderPipelineStateWithDescriptor:error:', pd, vm.alloc(8))
    require(state, 'layered pipeline rejected')
    rpd = descriptor()
    send(rpd, 'setRenderTargetArrayLength:', 2)
    bind(color(rpd, 0), targets[0], 2, 2)
    reject(rpd, 'attachment slice range')
    bind(color(rpd, 0), targets[0], 2, 1)
    cmd = send(queue, 'commandBuffer')
    enc = send(cmd, 'renderCommandEncoderWithDescriptor:', rpd)
    send(rpd, 'setRenderTargetArrayLength:', 1)
    send(enc, 'setRenderPipelineState:', state)
    send(enc, 'drawPrimitives:vertexStart:vertexCount:instanceCount:', 3, 0, 3, 2)
    submit(cmd, enc)
    originals[0, 2, 1] = bytes((255, 0, 0, 255)) * 77
    originals[0, 2, 2] = bytes((0, 255, 0, 255)) * 77
    for (slot, level, layer), data in originals.items():
        require(contents(targets[slot], level, layer) == data, f'layered mip {level} slice {layer} differs')
    print('PASS layered draw, nonzero base slice, 2 x 77 pixels and untouched siblings')

    # A 3D mip is one barrier subresource but has several renderable planes.
    desc = vm.obj('MTLTextureDescriptor',
                  dict(pixelFormat=70, width=22, height=14, depth=8, mipmapLevelCount=2,
                       arrayLength=1, textureType=7, usage=4, storageMode=0))
    volume = send(device, 'newTextureWithDescriptor:', desc)
    pixels, pitch = 11*7, 11*4
    box = (0, 0, 0, 11, 7, 4)
    marker = bytes((71, 62, 53, 44))*pixels
    data = vm.bytes(marker*4)
    abi._region(volume, box, 1, data, pitch, True, 0, 4*pixels)
    rpd = descriptor()
    dest = color(rpd, 0)
    bind(dest, volume, 1, 1)
    reject(rpd, '3D color attachment')
    bind(dest, volume, 1, 0)
    send(rpd, 'setRenderTargetArrayLength:', 2)
    send(dest, 'setDepthPlane:', 3)
    reject(rpd, '3D color attachment')
    send(dest, 'setDepthPlane:', 1)
    cmd = send(queue, 'commandBuffer')
    enc = send(cmd, 'renderCommandEncoderWithDescriptor:', rpd)
    send(enc, 'setRenderPipelineState:', state)
    send(enc, 'drawPrimitives:vertexStart:vertexCount:instanceCount:', 3, 0, 3, 2)
    submit(cmd, enc)
    vm.uc.mem_write(data, bytes(16*pixels))
    abi._region(volume, box, 1, data, pitch, False, 0, 4*pixels)
    expected = marker + originals[0, 2, 1] + originals[0, 2, 2] + marker
    require(vm.uc.mem_read(data, len(expected)) == expected, '3D depth plane pixels differ')
    print('PASS two 3D depth planes at mip 1 and two untouched neighbors')

    # Names, indices, exact MTLDataType and flags come from AIR metadata.
    source = (ROOT / 'tests/stage_inputs.metal').read_bytes()
    lib = vm.obj('MTLLibrary', vm.metal.checked(vm.metal.library(native, source, len(source), 1)))

    def function(name):
        return send(lib, 'newFunctionWithName:', vm.kit.nsstring(name))

    vs, plain, fs = map(function, ('with_attributes', 'position_only', 'buffer_fragment'))
    for selector in ('vertexAttributes', 'stageInputAttributes'):
        require(not send(plain, selector) and not send(fs, selector), 'attributes on a function with none')
        attrs = send(vs, selector)
        rows = []
        for i in range(send(attrs, 'count')):
            attr = send(attrs, 'objectAtIndex:', i)
            row = [vm.handle(send(attr, 'name'), 'NSString')]
            for key in ('attributeIndex', 'attributeType', 'isActive', 'isPatchData', 'isPatchControlPointData'):
                require(send(attr, 'respondsToSelector:', vm.objc.sel(key)), 'missing attribute selector')
                row.append(send(attr, key))
            rows.append(row)
        require(rows == [['position', 3, 4, 1, 0, 0], ['tint', 1, 6, 1, 0, 0]], f'attribute mismatch {rows}')
    print('PASS active input attributes, declaration order, indices, types, flags and nil input lists')

    # An attachmentless pass can populate a storage buffer from the fragment stage.
    pd = send(vm.objc.cls('MTLRenderPipelineDescriptor'), 'new')
    send(pd, 'setVertexFunction:', plain)
    send(pd, 'setFragmentFunction:', fs)
    state = send(device, 'newRenderPipelineStateWithDescriptor:error:', pd, vm.alloc(8))
    require(state, 'memory-only pipeline rejected')
    rpd = descriptor()
    require(send(rpd, 'defaultRasterSampleCount') == 0, 'unexpected default sample count')
    send(rpd, 'setRenderTargetWidth:', 11)
    send(rpd, 'setRenderTargetHeight:', 7)
    for count in (0, 3):
        send(rpd, 'setDefaultRasterSampleCount:', count)
        reject(rpd, 'explicit area and sample count')
    send(rpd, 'setDefaultRasterSampleCount:', 1)
    buf = send(device, 'newBufferWithLength:options:', 320, 0)
    address = send(buf, 'contents')
    vm.uc.mem_write(address, bytes(320))
    cmd = send(queue, 'commandBuffer')
    enc = send(cmd, 'renderCommandEncoderWithDescriptor:', rpd)
    send(enc, 'setRenderPipelineState:', state)
    send(enc, 'setFragmentBuffer:offset:atIndex:', buf, 0, 0)
    send(enc, 'drawPrimitives:vertexStart:vertexCount:', 3, 0, 3)
    submit(cmd, enc)
    result = struct.unpack('<80I', vm.uc.mem_read(address, 320))
    require(result == tuple(0x12340000+i for i in range(77)) + (0, 0, 0), 'buffer-only fragment output')
    print('PASS attachmentless render, all 77 fragment writes and 3 guard words')

    # Use the first and last entries of a full viewport array. Only the
    # scissored columns in the leftmost and rightmost views should change.
    send(pd, 'setVertexFunction:', function('viewport_vertex'))
    state = send(device, 'newRenderPipelineStateWithDescriptor:error:', pd, vm.alloc(8))
    require(state, 'viewport array pipeline rejected')
    views = b''.join(struct.pack('<6d', 7 if i == 15 else 0, 0, 4, 7, 0, 1) for i in range(16))
    rects = b''.join(struct.pack('<4Q', 9 if i == 15 else 1, 1, 2 if i in (0, 15) else 0, 5)
                     for i in range(16))
    cmd = send(queue, 'commandBuffer')
    enc = send(cmd, 'renderCommandEncoderWithDescriptor:', rpd)
    send(enc, 'setRenderPipelineState:', state)
    send(enc, 'setFragmentBuffer:offset:atIndex:', buf, 0, 0)
    for selector, payload in (('setViewports:count:', views), ('setScissorRects:count:', rects)):
        addr = vm.bytes(payload)
        for count in (0, 17):
            try:
                send(enc, selector, addr, count)
            except ValueError as error:
                require('viewport or scissor' in str(error), 'unexpected raster array rejection')
            else:
                raise AssertionError('accepted invalid raster array size')
        send(enc, selector, addr, 16)
        vm.uc.mem_write(addr, bytes(len(payload)))
    vm.uc.mem_write(address, bytes(320))
    send(enc, 'drawPrimitives:vertexStart:vertexCount:instanceCount:', 3, 0, 3, 16)
    submit(cmd, enc)
    result = struct.unpack('<80I', vm.uc.mem_read(address, 320))
    selected = {11*y+x for x in (1, 2, 9, 10) for y in range(1, 6)}
    expected = tuple(0x12340000+i if i in selected else 0 for i in range(80))
    require(result == expected, f'viewport array mask mismatch {[i for i, v in enumerate(result) if v]}')
    print('PASS 16 viewports and scissors, snapshotted guest arrays, 20 fragment writes')

    # The private depth array has no CPU mapping. Read each chosen subresource via a GPU blit.
    def read_depth(level, layer):
        w, h = 22 >> level, 14 >> level
        pitch = 256

        def encode(record, dst):
            record.op, record.a, record.b = 9, abi.textures[depth], dst
            record.args[:6] = (0, pitch, pitch * h, w, h, 1)
            record.args[9:11] = level, layer

        raw = abi._download(native, h * pitch, encode)
        return b''.join(raw[y * pitch : y * pitch + w * 4] for y in range(h))

    depth_pass = descriptor()
    z = send(depth_pass, 'depthAttachment')
    values = [(0, 2, 0.125), (1, 1, 0.25), (1, 2, 0.75)]
    for level, layer, value in values:
        bind(z, depth, level, layer)
        vm.uc.reg_write(D0, struct.unpack('<Q', struct.pack('<d', value))[0])
        send(z, 'setClearDepth:')
        cmd = send(queue, 'commandBuffer')
        submit(cmd, send(cmd, 'renderCommandEncoderWithDescriptor:', depth_pass))
    for level, layer, value in values:
        expected = struct.pack('<f', value) * ((22 >> level) * (14 >> level))
        require(read_depth(level, layer) == expected, f'depth mip {level} slice {layer} differs')
    print('PASS private Depth32Float mip and slice selection, distinct clears and GPU blit readbacks')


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
