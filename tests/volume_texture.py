"""Upload a pitched subvolume and verify every returned texel and untouched padding."""
import argparse
import ctypes as ct
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from drawable_queue import Metal, MetalABI, Record, commit_for_wait


def probe_swizzle(lib, check, own, device, queue, path):
    lib.rm_pipeline_compute.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_uint32, ct.c_bool] + [ct.c_uint32]*3
    lib.rm_pipeline_compute.restype = ct.c_void_p
    data = path.read_bytes()
    library = own(lib.rm_library(device, data, len(data), 0))
    fn = own(lib.rm_function(library, b'probe_swizzle'))
    pipeline = own(lib.rm_pipeline_compute(device, fn, 0, False, 0, 0, 0))
    root = own(lib.rm_texture(device, 70, 4, 1, 1, 0, 1))
    rgba = bytes(range(10, 26))
    check(lib.rm_region(root, True, 0, 0, 0, 4, 1, 16, rgba, 16))
    buf = own(lib.rm_buffer(device, 4096, 0, None))
    choices = (0x05040302, 0x05020304, 0x01000202, 0x01040302)
    for i, swizzle in enumerate(choices * 2):
        if i < len(choices):
            alias = own(lib.rm_texture_view_swizzle(root, 70, 2, 0, 1, 0, 1, swizzle))
        else:
            alias = own(lib.rm_texture_swizzle(device, 70, 4, 1, 1, 0, 1, 1, 2, 1, 1, swizzle))
            check(lib.rm_region(alias, True, 0, 0, 0, 4, 1, 16, rgba, 16))
        ct.memset(check(lib.rm_contents(buf)), 0xcd, 16)
        records = (Record * 6)(Record(2), Record(11, 0, pipeline), Record(12, 0, buf),
                               Record(15, 0, alias), Record(19), Record(4))
        records[4].args[:6] = 1, 1, 1, 4, 1, 1
        cmd = own(lib.rm_record(queue, records, 6))
        check(commit_for_wait(lib, cmd))
        check(lib.rm_wait(cmd, False))
        pixels = ct.string_at(check(lib.rm_contents(buf)), 16)
        expect = bytes((0, 255, *rgba[p:p+4])[c] for p in range(0, 16, 4)
                       for c in swizzle.to_bytes(4, 'little'))
        assert pixels == expect, (pixels, expect)
    assert not lib.rm_texture_view_swizzle(root, 70, 2, 0, 1, 0, 1, 0x05040306)
    print('PASS sampled texture and view swizzles, including BGRA, repeated red and alpha one')


def probe_simd32(lib, check, own, device, queue, path):
    import struct
    lib.rm_pipeline_compute.argtypes = [ct.c_void_p, ct.c_void_p, ct.c_uint32, ct.c_bool] + [ct.c_uint32]*3
    lib.rm_pipeline_compute.restype = ct.c_void_p
    data = path.read_bytes()
    library = own(lib.rm_library(device, data, len(data), 0))
    fn = own(lib.rm_function(library, b'probe_simd32'))
    pipeline = own(lib.rm_pipeline_compute(device, fn, 0, False, 0, 0, 0))
    size = 4 * 96 * 32
    buf = own(lib.rm_buffer(device, size, 0, None))
    ct.memset(check(lib.rm_contents(buf)), 0xcd, size)
    commands = (Record * 5)(Record(2), Record(11, 0, pipeline), Record(12, 0, buf),
                            Record(19), Record(4))
    commands[3].args[:6] = 4, 1, 1, 96, 1, 1
    cmd = own(lib.rm_record(queue, commands, 5))
    check(commit_for_wait(lib, cmd))
    check(lib.rm_wait(cmd, False))
    values = ct.string_at(check(lib.rm_contents(buf)), size)
    for gid, actual in enumerate(struct.iter_unpack('<8I', values)):
        base = gid & ~31
        expected = (32, gid % 32, sum(range(base+1, base+33)), base+32, gid ^ 17, base+7, 1, 0)
        if actual != expected:
            raise AssertionError((gid, actual, expected))
    print('PASS 384 lanes, 12 SIMD groups, lane IDs, sum, max, shuffle, broadcast and votes')


def probe_extent(lib, check, own, device, queue):
    # The first clear covers the image. A second one covers only one
    # 32-pixel tile. Verify every pixel after the transfer to shared memory.
    target = own(lib.rm_texture(device, 70, 64, 64, 4, 2, 1))
    dst = own(lib.rm_buffer(device, 64*64*4, 0, None))
    records = (Record * 8)(Record(3, 0, target), Record(4), Record(61),
                           Record(3, 0, target), Record(4), Record(1),
                           Record(9, 0, target, dst), Record(4))
    records[0].args[:2] = records[3].args[:2] = 2, 1
    records[0].floats[:4] = 0, 0, 1, 1
    records[2].args[:2] = 32, 32
    records[3].floats[:4] = 1, 0, 0, 1
    records[6].args[:6] = 0, 256, 16384, 64, 64, 1
    cmd = own(lib.rm_record(queue, records, len(records)))
    check(commit_for_wait(lib, cmd))
    check(lib.rm_wait(cmd, False))
    result = ct.string_at(check(lib.rm_contents(dst)), 64*64*4)
    red, blue = bytes([255, 0, 0, 255]), bytes([0, 0, 255, 255])
    assert result == (red*32 + blue*32)*32 + blue*(64*32), 'incorrect partial render area'
    print('PASS partial render area and preservation of adjacent tiles')


def probe_managed_volume(lib, check, own, device, queue):
    # Verify both named CPU storage and the separate GPU copy. The second
    # level is 4 x 3 x 4. Leave a guard plane before and after the transfer.
    def texture():
        return own(lib.rm_texture_with_depth(device, 70, 8, 6, 1, 1, 2, 1, 7, 1, 8))
    src, dst = texture(), texture()
    n = 256
    data = bytes((i * 13 + 7) % 251 for i in range(n))
    buf = (ct.c_uint8 * n)(*([255]*n))
    check(lib.rm_region_volume(src, True, 1, 1, 0, 3, 3, 24, data, n, 0, 1, 2, 96))
    init = bytes([253]*192)
    check(lib.rm_region_volume(dst, True, 1, 0, 0, 4, 3, 16, init, len(init), 0, 0, 4, 48))
    records = (Record * 4)(Record(1), Record(7, 2, src, dst), Record(49, 0, dst), Record(4))
    records[1].args[:] = 1, 0, 1, 1, 0, 0, 0, 1, 1, 0, 3, 3
    records[2].args[:2] = 0, 1
    cmd = own(lib.rm_record(queue, records, 4))
    check(commit_for_wait(lib, cmd))
    check(lib.rm_wait(cmd, False))
    check(lib.rm_region_volume(dst, False, 1, 0, 0, 4, 3, 20, buf, n, 0, 0, 4, 64))
    expected = bytearray([255]*n)
    for z in range(4):
        for y in range(3):
            at = z*64 + y*20
            expected[at:at+16] = bytes([253])*16
            if 1 <= z <= 2:
                start = (z-1)*96 + y*24
                expected[at:at+12] = data[start:start+12]
    assert bytes(buf) == expected, 'managed volume copy, guard texels or padding changed'
    assert not lib.rm_region_volume(dst, False, 1, 0, 0, 4, 3, 20, buf, n, 0, 2, 3, 64)
    print('PASS managed mip volume upload, GPU copy, synchronization and pitched readback')


def test(dll, gpu, shader=None, reduction=None):
    metal = Metal(dll.resolve())
    check, lib = metal.checked, metal.lib
    with ExitStack() as stack:
        def own(ptr):
            check(ptr)
            stack.callback(metal.destroy, ptr)
            return ptr

        device = own(metal.pick(gpu))
        vm = SimpleNamespace(metal=metal, abi=SimpleNamespace(layout={}, ref_offsets={}),
                             extension=SimpleNamespace(experimental_family=4),
                             uc=SimpleNamespace(query=lambda _: 4096))
        abi = MetalABI(vm)
        abi._bind()
        profile = abi.supports_family(device, 1004)
        assert not abi.supports_family(device, 1005)
        queue = own(lib.rm_object(device, 1, 8))
        probe_extent(lib, check, own, device, queue)
        probe_managed_volume(lib, check, own, device, queue)
        if reduction:
            assert not abi.supports_family(device, 5001)
            vm.extension.experimental_family = 5001
            if not abi.supports_family(device, 5001) or abi.supports_family(device, 1004):
                raise ValueError('requires the isolated, fixed-width SIMD32 compute profile')
            probe_simd32(lib, check, own, device, queue, reduction)
            vm.extension.experimental_family = 4
        if shader:
            probe_swizzle(lib, check, own, device, queue, shader)
        tex = own(lib.rm_texture_with_depth(device, 70, 16, 16, 1, 2, 2, 1, 7, 1, 8))
        size = 4096
        src = own(lib.rm_buffer(device, size, 0, None))
        dst = own(lib.rm_buffer(device, size, 0, None))
        payload = bytes((x * 13 + x // 31) % 251 for x in range(size))
        ct.memmove(check(lib.rm_contents(src)), payload, size)
        out = check(lib.rm_contents(dst))
        ct.memset(out, 255, size)
        # Nonzero origin (1,2,1) at level one, 5 x 4 x 3 RGBA8 texels.
        records = (Record * 4)(Record(1), Record(8, 0, src, tex), Record(9, 0, tex, dst), Record(4))
        records[1].args[:] = 16, 64, 384, 5, 4, 3, 1, 2, 1, 1, 0, 0
        records[2].args[:] = 32, 32, 160, 5, 4, 3, 1, 2, 1, 1, 0, 0
        cmd = own(lib.rm_record(queue, records, 4))
        check(commit_for_wait(lib, cmd))
        check(lib.rm_wait(cmd, False))
        expect = bytearray([255] * size)
        for z in range(3):
            for y in range(4):
                a, b = 16 + z * 384 + y * 64, 32 + z * 160 + y * 32
                expect[b:b + 20] = payload[a:a + 20]
        assert ct.string_at(out, size) == expect, 'bad pitched volume roundtrip'
        print(f'PASS pitched 3D texture upload/download, profile 4 available: {profile}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--backend', type=Path, required=True)
    parser.add_argument('--gpu', default='4060')
    parser.add_argument('--swizzle', type=Path, help='compiled tests/swizzle.metal library')
    parser.add_argument('--reduction', type=Path, help='compiled tests/simd_reduction.metal library')
    options = parser.parse_args()
    test(options.backend, options.gpu, options.swizzle, options.reduction)
